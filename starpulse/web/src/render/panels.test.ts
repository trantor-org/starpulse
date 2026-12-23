import { describe, expect, it } from "vitest";
import { runner, taskPanel } from "./panels";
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
          ledger: {},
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
