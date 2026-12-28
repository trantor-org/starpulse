// @vitest-environment jsdom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";
import { parksOf } from "../../api/pageStream";
import { fmtAt } from "../../shared/clock";
import { applyTaskRecord, offBoardTask, type KanbanTask } from "./kanbanModel";
import { TaskView } from "./TaskView";
import { detailOf, props, record, task } from "../../tests/taskViewFixtures";
import { card } from "../../tests/cards";
import { LIFECYCLE_ROLES } from "../../tests/lifecycleRoles";
import { spelled } from "../../tests/spelled";

const SOURCE = "incident.ci.wedged";
const LINK = {
  kind: "INCIDENT" as const,
  task: { key: "TASK-7" },
  title: null,
  state: null,
  criterion: null,
  source: SOURCE,
};
const PARKED = "Waiting on TASK-7: incident.ci.wedged reaches this task; it is released when TASK-7 is Done.";

afterEach(() => vi.unstubAllGlobals());

/** The dialog once every read it starts has answered, with `reads` answering the list of other tasks by its record. */
async function mounted(
  over: Partial<Parameters<typeof TaskView>[0]>,
  reads: Record<string, object>,
): Promise<HTMLElement> {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => {
      if (url.includes("/comments?")) {
        const comments = [{ n: 1, at: "2026-12-12T09:00:00Z", actor: "task-actor", text: PARKED }];
        return Response.json(spelled({ nextPageToken: "", totalSize: 1, comments }));
      }
      const asked = [...decodeURIComponent(url).matchAll(/id = "([^"]+)"/g)].map((m) => m[1]!);
      const found = asked.flatMap((key) => {
        const read = reads[key] as { status: string } | undefined;
        return read ? [{ ...read, key, state: read.status }] : [];
      });
      return Response.json(spelled({ nextPageToken: "", tasks: found }));
    }),
  );
  const host = document.createElement("div"),
    root = createRoot(host);
  await act(async () => {
    root.render(<TaskView {...props(over)} />);
    await new Promise((done) => setTimeout(done));
  });
  await act(async () => {
    await new Promise((done) => setTimeout(done));
  });
  const drawn = host.cloneNode(true) as HTMLElement;
  act(() => root.unmount());
  return drawn;
}

const section = (host: HTMLElement, name: string) =>
  [...host.querySelectorAll(".tvrail .sec")].find((s) => s.querySelector(".sh .t")?.textContent === name);

/** A dialog parked once by an incident, with TASK-22833's link to it as the record read answered it, finished or not. */
const linked = (done: boolean) => {
  const link = {
    ...LINK,
    task: { key: "TASK-23026" },
    source: "incident.global.actor-restarts-archived-task-session",
    title: "Unwedge CI",
    state: done ? "done" : "in_progress",
    done,
  };
  const drawn: KanbanTask = { ...task, dependencies: ["TASK-23026"], parks: parksOf([link]) };
  return mounted({ task: drawn, tasks: [drawn], detail: detailOf(record, { dependencies: [link] }) }, {});
};

describe("a task record's incident link", () => {
  it("is listed under Depends on as Done once its incident is over, parking nothing and keeping its history", async () => {
    const host = await linked(true),
      deps = section(host, "Dependencies")!;

    expect(host.querySelector("#comments")!.textContent).toContain(PARKED);
    expect(deps.textContent).not.toContain("Parked by");
    expect(deps.querySelector(".lb")!.textContent).toBe("Depends on");
    expect(deps.querySelector("button.dep")!.textContent).toBe("TASK-23026⚡ Unwedge CIDone");
  });

  it("parks the task while its incident is open", async () => {
    const deps = section(await linked(false), "Dependencies")!;

    expect(deps.textContent).toContain("⚡ Parked by incident.global.actor-restarts-archived-task-session");
    expect(deps.textContent).not.toContain("Depends on");
  });
});

describe("a task record's incident parks", () => {
  it("reach the card from its Detail's dependencies, so a task off the snapshot keeps them", () => {
    const stored = { ...record, status: "Done", dependencies: ["TASK-7"] };
    const drawn = offBoardTask("TASK-9", stored, LIFECYCLE_ROLES, [LINK])!;

    expect(drawn.parks).toEqual([{ id: "TASK-7", source: SOURCE }]);
    expect(applyTaskRecord(drawn, { ...stored, dependencies: [] }).parks).toEqual([]);
  });
});

describe("a task actor failure that moved no task", () => {
  const failed = (reason: string, startedOn: string) => ({ reason, startedOn: Date.parse(startedOn) / 1000 });

  it("is listed under Activity in the task-actor fold, oldest first, each line with its reason", async () => {
    const faults = [
      failed("fact pr_failing: the comments are unreadable", "2026-12-26T16:00:00Z"),
      failed("lane: not written: the board refused", "2026-12-26T17:00:00Z"),
    ];
    const host = await mounted({ linked: { task: detailOf(record), milestone: null, docs: [], faults } }, {});

    const fold = host.querySelector("#activity .mgroup")!;
    expect(fold.querySelector("summary .who")!.textContent).toBe("task-actor");
    expect(fold.querySelector("summary .n")!.textContent).toBe("2");
    expect(fold.querySelector("summary span:last-child")!.textContent).toBe(fmtAt(faults[1]!.startedOn));
    const lines = fold.querySelector(".acts2")!.textContent!;
    expect(lines.indexOf("comments are unreadable")).toBeGreaterThan(-1);
    expect(lines.indexOf("the board refused")).toBeGreaterThan(lines.indexOf("comments are unreadable"));
  });
});

describe("an incident owner's dialog", () => {
  const owner: KanbanTask = { ...task, id: "TASK-7", labels: ["incident"], dependencies: [] };
  const parked = Array.from({ length: 8 }, (_, i) =>
    card(`TASK-${101 + i}`, "waiting", { dependencies: ["TASK-7"], labels: i === 0 ? ["incident"] : [] }),
  );
  const incident = {
    source: SOURCE,
    openedAt: 500,
    finders: ["claude:0a1b2c3d-0000", "codex:9f8e"],
    topic: "ci",
    failingPull: true,
    fixPulls: ["https://github.com/o/r/pull/31"],
    parked: [...parked, card("TASK-200", "done")].map((t) => ({ id: t.id, key: t.id })),
  };

  it("lists the incident and every task it parked, nested incident owners marked", async () => {
    const reads = { "TASK-200": { ...record, title: "Long done", status: "done", labels: [] } };
    const host = await mounted(
      { task: owner, tasks: [owner, ...parked], detail: detailOf(record, { rel: { incident } }) },
      reads,
    );

    const found = section(host, "Incident")!;
    for (const text of [SOURCE, "claude:0a1b2c3d-0000", "codex:9f8e", "ci · failing pull requests only"])
      expect(found.textContent).toContain(text);
    expect([...found.querySelectorAll(".props td:first-child")].map((td) => td.textContent)).toContain("topic");
    expect(found.textContent).not.toContain("scope");
    expect(found.querySelector('a[href="https://github.com/o/r/pull/31"]')!.textContent).toContain("o/r#31");
    expect([...found.querySelectorAll(".dep .id")].map((id) => id.textContent)).toEqual(
      incident.parked.map((ref) => ref.key),
    );
    expect([...found.querySelectorAll(".dep .tt")].slice(0, 2).map((t) => t.textContent)).toEqual([
      "⚡ title TASK-101",
      "title TASK-102",
    ]);
    expect(found.textContent).toContain("Long done");
  });

  it("draws no Incident section on a task that owns none", async () => {
    const host = await mounted({ task: { ...owner, labels: [] }, detail: detailOf(record, { rel: { incident } }) }, {});

    expect(section(host, "Incident")).toBeUndefined();
  });
});
