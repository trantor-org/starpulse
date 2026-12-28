// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from "vitest";
import { fillWaits, runner, taskPanel } from "./panels";
import { streamedLinks } from "../api/streamedLinks";
import { merge } from "./sky";
import type { RawTask, Snapshot } from "../api";

const task = (extra: Partial<RawTask> = {}): RawTask => ({
  id: "PROJ-7",
  title: "Draw <flows>",
  state: "in_progress",
  model: "standard",
  effort: "high",
  labels: ["size-3"],
  description: "Draw the flow.",
  ...extra,
});
const sky = (tasks: RawTask[]) =>
  merge({
    graphs: ["board"],
    flows: [
      {
        name: "board",
        agents: tasks,
        machine: {
          states: [{ id: "in_progress", name: "In Progress", initial: true, final: false }],
          transitions: [],
        },
      },
    ],
    dags: [],
    settled: {},
    error: null,
    now: 0,
  } as Snapshot);
const panel = (o: RawTask, search = "") =>
  taskPanel(o, sky([o]), (id) => (id === "in_progress" ? "In Progress" : id), search);

describe("the task panel", () => {
  it("links a wait on one criterion to the task that holds it", () => {
    const html = panel(task({ dependencies: ["PROJ-1#2"] }));

    expect(html).toContain('task=PROJ-1"');
    expect(html).toContain("PROJ-1#2");
  });

  it("shows the task's state, model, effort and labels, and leaves its description to the Kanban", () => {
    const html = panel(task());

    expect(html).toContain("PROJ-7 — Draw &lt;flows&gt;");
    expect(html).toContain("<td>Status</td><td>In Progress</td>");
    expect(html).toContain("<td>Model</td><td>standard</td>");
    expect(html).toContain("<td>Effort</td><td>high</td>");
    expect(html).toContain('<span class="chip">size-3</span>');
    expect(html).not.toContain("Draw the flow.");
    expect(html).not.toContain('class="desc"');
  });

  it("opens the task and its dependencies in the page's own Kanban", () => {
    const html = panel(task({ dependencies: ["PROJ-2156"] }));

    expect(html).toContain('<a href="?view=kanban&amp;task=PROJ-2156">PROJ-2156</a>');
    expect(html).toContain('<a href="?view=kanban&amp;task=PROJ-7">Open on board ↗</a>');
  });

  it("keeps the page's other parameters on its Kanban link", () => {
    expect(panel(task(), "?demo&view=star-map")).toContain(
      '<a href="?demo&amp;view=kanban&amp;task=PROJ-7">Open on board ↗</a>',
    );
  });

  it("links each pull request by its number", () => {
    const html = panel(
      task({ prs: ["https://github.com/acme/widgets/pull/1750", "https://github.com/acme/widgets/pull/1751/"] }),
    );

    expect(html).toContain(
      '<a href="https://github.com/acme/widgets/pull/1750" target="_blank" rel="noopener">#1750</a>',
    );
    expect(html).toContain(
      '<a href="https://github.com/acme/widgets/pull/1751/" target="_blank" rel="noopener">#1751</a>',
    );
  });

  it("says so when the task has no dependencies or pull request", () => {
    const html = panel(task());

    expect(html).toContain("<td>Depends on</td><td>none</td>");
    expect(html).toContain("<td>Pull request</td><td>none</td>");
  });
});

describe("the task panel of a card that carries no link", () => {
  const relations = (answer: () => Response) => {
    const calls: string[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) => (calls.push(url), answer())),
    );
    return calls;
  };
  const waits = () =>
    Response.json({
      position: 1,
      nextPageToken: "",
      taskRelations: [
        { type: "WAITS_ON", taskKey: "PROJ-7", relatedTaskKey: "PROJ-1", criterion: 2, source: null, done: true },
        { type: "FOLLOWS", taskKey: "PROJ-7", relatedTaskKey: "PROJ-3", criterion: null, source: null, done: null },
        { type: "WAITS_ON", taskKey: "PROJ-7", relatedTaskKey: "PROJ-4", criterion: null, source: "i", done: false },
      ],
    });
  const drawn = (o: RawTask) => {
    const host = document.createElement("div");
    host.innerHTML = panel(o);
    return { host, cell: () => host.querySelector(".waits td:last-child")!.textContent };
  };
  afterEach(() => {
    vi.unstubAllGlobals();
    streamedLinks.clear();
  });

  it("reads the task's relations as it opens and links each task it waits on", async () => {
    const calls = relations(waits);
    const o = task({ dependencies: [] });
    const { host, cell } = drawn(o);

    const filled = fillWaits(host, o);
    expect(cell()).toBe("reading…");
    await filled;

    expect(cell()).toBe("PROJ-1#2, PROJ-4");
    expect(host.querySelector(".waits a")!.getAttribute("href")).toContain("task=PROJ-1");
    expect(calls).toEqual([`/api/v1/taskRelations?pageSize=1000&filter=${encodeURIComponent('taskId="PROJ-7"')}`]);
  });

  it("draws the links the change stream's card held, reading nothing", async () => {
    const calls = relations(waits);
    streamedLinks.mark("PROJ-7", { dependencies: ["PROJ-9"] });
    const o = task({ dependencies: [] });
    const { host, cell } = drawn(o);

    await fillWaits(host, o);

    expect([cell(), calls]).toEqual(["PROJ-9", []]);
  });

  it("draws the links of its own read already loaded, reading nothing", async () => {
    const calls = relations(waits);
    const o = task({ dependencies: [] });
    const { host, cell } = drawn(o);
    const dependencies = [{ kind: "TASK", source: null, criterion: null, task: { key: "PROJ-8" } }];

    await fillWaits(host, o, { fresh: () => ({ got: { task: { dependencies } } }) as never });

    expect([cell(), calls]).toEqual(["PROJ-8", []]);
  });

  it("says none when it waits on nothing, and could not be read when the read is refused", async () => {
    const o = task({ dependencies: [] });
    relations(() => Response.json({ position: 1, nextPageToken: "", taskRelations: [] }));
    const free = drawn(o);
    await fillWaits(free.host, o);
    relations(() => new Response("{}", { status: 503 }));
    const unread = drawn(o);
    await fillWaits(unread.host, o);

    expect([free.cell(), unread.cell()]).toEqual(["none", "could not be read"]);
  });

  it("reads nothing for a finished task the board no longer holds, which the map lists no links of", async () => {
    const calls = relations(waits);
    const o = task();
    const { host, cell } = drawn(o);

    await fillWaits(host, o);

    expect([cell(), calls]).toEqual(["none", []]);
  });
});

describe("runner", () => {
  it("names the runner a DAG's instance prefix points at, and capitalises an unknown one", () => {
    expect(["temporal/nightly", "github/ci", "woodpecker/push", "dagu/x", "airflow/y"].map(runner)).toEqual([
      "Temporal",
      "GitHub",
      "Woodpecker",
      "Dagu",
      "Airflow",
    ]);
  });
});
