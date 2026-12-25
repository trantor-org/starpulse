import { describe, expect, it, vi } from "vitest";
import { lensStates, progressRead, starRead } from "./starReads";
import { kanbanReads } from "./kanbanReads";
import type { Ask } from "./v1";
import type { RawTask } from ".";

const step = (state: string, event: string) => ({ state, event });
const QA = { round: "ROUND_STARTED", starts: { UI_STARTED: "ui" }, labels: { PASSED: "PASS", FOUND: "CHANGES" } };
const LENSES = ["ux", "ui", "code"];

describe("a qa row's lens states", () => {
  it("queues every lens before a round is recorded", () => {
    expect(lensStates([step("ux", "PASSED")], LENSES, QA)).toEqual({ ux: "queued", ui: "queued", code: "queued" });
  });

  it("gives each lens the label of the verdict recorded while the round stood at it, and marks a started one running", () => {
    const trail = [
      step("ux", "ROUND_STARTED"),
      step("ux", "UI_STARTED"),
      step("ui", "PASSED"),
      step("code_dirty", "ADVANCED"),
      step("code", "FOUND"),
    ];
    expect(lensStates(trail, LENSES, QA)).toEqual({ ux: "PASS", ui: "running", code: "CHANGES" });
  });

  it("forgets the verdicts of an earlier round", () => {
    const trail = [step("ux", "ROUND_STARTED"), step("ui", "PASSED"), step("ux", "ROUND_STARTED")];
    expect(lensStates(trail, LENSES, QA)).toEqual({ ux: "queued", ui: "queued", code: "queued" });
  });
});

const state = (id: string, initial = false, final = false) => ({ id, initial, final });
const record = (name: string, over: object = {}) => ({
  name,
  states: [state("a", true)],
  transitions: [],
  children: [],
  parents: [],
  ...over,
});
const RECORDS: Record<string, object> = {
  board: record("board", {
    states: [state("new", true), state("ready"), state("done", false, true)],
    transitions: [
      { event: "CUT", from: "ready", to: "done" },
      { event: "CREATE", from: "new", to: "ready" },
    ],
    geometry: { levels: [{ lines: 1 }], review: { nodes: [] } },
  }),
  "in-progress": record("in-progress", {
    states: [state("build", true), state("qa"), state("shipped", false, true)],
    geometry: { levels: [{ name: "in-progress", branches: [{ machine: "mitigate" }], edges: [] }] },
    children: [{ machine: "qa", state: "qa" }],
  }),
  qa: record("qa", { states: [state("ux", true), state("ux_dirty"), state("done", false, true)], starMap: QA }),
};
const summary = (id: string, st: string, over: object = {}) => ({
  id,
  state: st,
  title: id,
  labels: [],
  dependencies: [],
  rel: { pull_requests: [] },
  updatedAt: 50,
  ...over,
});

/** An `Ask` over these records and lists; every asked URL is kept, and an unknown one is refused. */
function fake(tasks: Record<string, object[]> = {}) {
  const asked: string[] = [];
  const ask: Ask = async <T>(url: string) => {
    asked.push(url);
    const page = (items: unknown[]) => ({ position: 4, items, next: null }) as T;
    const [path, query = ""] = url.split("?");
    if (path === "/api/board") return { taskPrefix: "PROJ", roles: { done: "done", working: "in_progress" } } as T;
    if (path === "/api/tasks") return page(tasks[query.split("=")[0]!] ?? []);
    // two pages, so a list the server cuts is followed
    // two pages of one row each, so a row read the server cuts is followed; a row names its Task by id
    if (path === "/api/v1/machines/-/rows") {
      const [id, next] = query.includes("pageToken=") ? ["PROJ-7", ""] : ["PROJ-6", "m"];
      return { position: 4, rows: [{ machine: "build", id, taskId: "0190-uuid" }], nextPageToken: next } as T;
    }
    if (path === "/api/v1/machines") {
      const [first, ...rest] = Object.values(RECORDS);
      return (
        query.includes("pageToken=") ? { machines: rest, nextPageToken: "" } : { machines: [first], nextPageToken: "n" }
      ) as T;
    }
    if (path!.startsWith("/api/tasks/"))
      return page([{ machine: "qa", trail: [step("ux", "ROUND_STARTED"), step("ux", "ROUND_STARTED")] }]);
    return RECORDS[path!.split("/")[4]!] as T;
  };
  return { ask, asked };
}

describe("the Star Map's read", () => {
  const since = "2026-12-18T12:00:00.000Z";

  it("takes the Board's layout from its machine's geometry, and lays a machine's transitions out by source state", async () => {
    const { ask } = fake();
    const read = await starRead(ask, kanbanReads(ask), since);

    expect([read.board.layout, read.board.review]).toEqual([[{ lines: 1 }], { nodes: [] }]);
    expect(read.board.machines[0]!.transitions.map((t) => t.event)).toEqual(["CREATE", "CUT"]);
  });

  it("asks for the open Tasks' machine rows alone, every page of them, each holding the key of its Task", async () => {
    const { ask, asked } = fake();
    const read = await starRead(ask, kanbanReads(ask), since);

    expect(asked.filter((url) => /\/rows/.test(url))).toEqual([
      "/api/v1/machines/-/rows?pageSize=500&filter=open%3Dtrue",
      "/api/v1/machines/-/rows?pageSize=500&filter=open%3Dtrue&pageToken=m",
    ]);
    expect(read.tasks.machineTasks).toEqual([
      { machine: "build", id: "PROJ-6", task: "PROJ-6", taskId: "0190-uuid" },
      { machine: "build", id: "PROJ-7", task: "PROJ-7", taskId: "0190-uuid" },
    ]);
  });

  it("orders the machines the Board first then by name without a locale compare, whose first call builds a collator on a cold page", async () => {
    const { ask } = fake();
    const compared = vi.spyOn(String.prototype, "localeCompare");
    const read = await starRead(ask, kanbanReads(ask), since);

    expect(read.board.machines.map((m) => m.name)).toEqual(["board", "in-progress", "qa"]);
    expect(compared).not.toHaveBeenCalled();
    compared.mockRestore();
  });

  it("settles each done Task the finished and archived lists name once, and none the open list still holds", async () => {
    const gone = summary("PROJ-2", "done", { completeTime: 40 }),
      kept = summary("PROJ-3", "done");
    const { ask } = fake({
      limit: [kept],
      completeTime: [gone, kept],
      archiveTime: [gone, summary("PROJ-4", "ready")],
    });
    const read = await starRead(ask, kanbanReads(ask), since);

    expect(read.tasks.settled.map((s) => [s.id, s.at])).toEqual([["PROJ-2", 40]]);
  });

  it("is refused without the board's machine, rather than drawing a Board with no place for a Task", async () => {
    const { ask } = fake();
    const none: Ask = async <T>(url: string) =>
      url.startsWith("/api/v1/machines?") ? ({ machines: [], nextPageToken: "" } as T) : ask<T>(url);
    await expect(starRead(none, kanbanReads(none), since)).rejects.toThrow("board's machine");
  });

  it("is refused when a later page of machine definitions goes unanswered, rather than drawing without them", async () => {
    const { ask } = fake();
    const cut: Ask = async <T>(url: string) => (url.includes("pageToken=") ? undefined : ask<T>(url));
    await expect(starRead(cut, kanbanReads(cut), since)).rejects.toThrow("no answer:");
  });

  it("reads every machine definition from the full list, each page of it, and none by name", async () => {
    const { ask, asked } = fake();
    const read = await starRead(ask, kanbanReads(ask), since);

    expect(read.board.machines.map((m) => m.name)).toEqual(["board", "in-progress", "qa"]);
    expect(asked.filter((url) => /\/machines(\/(?!-)|\?|$)/.test(url))).toEqual([
      "/api/v1/machines?view=FULL&pageSize=25",
      "/api/v1/machines?view=FULL&pageSize=25&pageToken=n",
    ]);
  });
});

describe("the In Progress level", () => {
  const card = (id: string, phase: string | null, over: object = {}) =>
    ({ id, state: "in_progress", stored: { phase, substate: "triage" }, ...over }) as unknown as RawTask;

  it("places each working Task in its phase, and counts the rounds and lenses of one in qa", async () => {
    const { ask, asked } = fake();
    const machines = kanbanReads(ask);
    await machines.every();
    const model = await progressRead(
      ask,
      machines,
      [
        card("PROJ-1", "qa"),
        card("PROJ-2", "unknown", { skill: { name: "mitigate" } }),
        card("PROJ-3", "qa", { state: "review" }),
      ],
      "in_progress",
    );

    expect(model.lenses).toEqual(["ux"]);
    expect(model.tasks).toEqual([
      { id: "PROJ-1", phase: "qa", round: 2, lenses: { ux: "queued" } },
      { id: "PROJ-2", phase: "build", round: null, lenses: null },
    ]);
    expect(asked.filter((url) => url.startsWith("/api/tasks/"))).toEqual(["/api/tasks/PROJ-1/rows"]);
  });
});
