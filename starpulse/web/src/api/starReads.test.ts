import { describe, expect, it, vi } from "vitest";
import { lensStates, progressRead, starRead, wholeRows } from "./starReads";
import { kanbanReads } from "./kanbanReads";
import type { Ask } from "./v1";
import type { RawTask } from ".";
import { v1History, v1Milestones, v1Tasks } from "../tests/v1Answers";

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

  it("gives a verdict recorded after a lens failed the round to the lens the round stood at", () => {
    const trail = [step("ux", "ROUND_STARTED"), step("ui_failed", "FOUND"), step("code_failed", "PASSED")];
    expect(lensStates(trail, LENSES, QA)).toEqual({ ux: "CHANGES", ui: "PASS", code: "queued" });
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
    children: [{ machine: "in-progress", state: "in_progress" }],
  }),
  "in-progress": record("in-progress", {
    states: [state("build", true), state("qa"), state("shipped", false, true)],
    children: [{ machine: "qa", state: "qa" }],
  }),
  qa: record("qa", {
    states: [state("ux", true), state("ux_dirty"), state("ux_failed"), state("done", false, true)],
    transitions: [{ event: "ROUND_STARTED", from: "ux", to: "ux" }],
    starMap: QA,
  }),
};
const DRAWINGS: Record<string, object> = {
  board: { levels: [{ lines: 1 }], review: { nodes: [] } },
  "in-progress": { levels: [{ name: "in-progress", edges: [] }] },
  qa: { steps: [] },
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

/** An `Ask` over these records and lists; every asked URL is kept, and an unknown one is refused. `tasks` holds the open list and those a filter by the field named keeps. */
function fake(tasks: { open?: object[]; completedOn?: object[]; archivedOn?: object[] } = {}) {
  const asked: string[] = [];
  const ask: Ask = async <T>(url: string) => {
    asked.push(url);
    const [path, query = ""] = url.split("?");
    if (path === "/api/v1/board") {
      const roles = { done: "done", working: "in_progress" };
      return { taskPrefix: "PROJ", roles, phaseMachine: "in-progress" } as T;
    }
    if (path === "/api/v1/milestones") return v1Milestones(["m-1"]) as T;
    if (path === "/api/v1/tasks") {
      const field = /filter=(completedOn|archivedOn)/.exec(query)?.[1] as "completedOn" | "archivedOn" | undefined;
      return v1Tasks(4, tasks[field ?? "open"] ?? []) as T;
    }
    // two pages, so a list the server cuts is followed
    // two pages of one entry each, so a history the server cuts is followed; an entry names its Task by id
    if (path === "/api/v1/machines/-/history") {
      const [id, nextPageToken] = query.includes("pageToken=") ? ["PROJ-7", ""] : ["PROJ-6", "m"];
      return { ...v1History([{ machine: "build", id, state: "a", active: 1 }], false, 4), nextPageToken } as T;
    }
    if (path === "/api/v1/machines") {
      const [first, ...rest] = Object.values(RECORDS);
      return (
        query.includes("pageToken=") ? { machines: rest, nextPageToken: "" } : { machines: [first], nextPageToken: "n" }
      ) as T;
    }
    if (path === "/api/v1/machines/qa/history") {
      // two round starts: the first found changes, the second passed
      const trail = [
        step("ux", "ROUND_STARTED"),
        step("ux_dirty", "FOUND"),
        step("ux", "ROUND_STARTED"),
        step("done", "PASSED"),
      ].map((s, at) => ({ ...s, at }));
      return v1History([{ machine: "qa", id: "PROJ-1", trail }], true, 4) as T;
    }
    const [, , , , name, part] = path!.split("/");
    return (part === "drawing" ? DRAWINGS : RECORDS)[name!] as T;
  };
  return { ask, asked };
}

describe("the Star Map's read", () => {
  const since = "2026-12-18T12:00:00.000Z";
  /** The whole Board: the first picture's reads, then those behind it. */
  const whole = async (ask: Ask) => (await starRead(ask, kanbanReads(ask))).later(since, () => {});

  it("takes the Board's layout from its machine's drawing and the phase machine from the Board, and lays a machine's transitions out by source state", async () => {
    const { ask } = fake();
    const read = await whole(ask);

    expect([read.board.layout, read.board.review]).toEqual([[{ lines: 1 }], { nodes: [] }]);
    expect(read.board.machines[0]!.transitions.map((t) => t.event)).toEqual(["CREATE", "CUT"]);
    expect(read.board.phaseMachine).toBe("in-progress");
  });

  it("draws first from the open tasks, their rows, the machines, the Board and its drawing, then reads the finished tasks ahead of the rest", async () => {
    const { ask, asked } = fake({ completedOn: [summary("PROJ-2", "done", { completedOn: 40 })] });
    const { read, later } = await starRead(ask, kanbanReads(ask));

    const list = "/api/v1/tasks?pageSize=250";
    expect(asked.filter((url) => !url.includes("pageToken="))).toEqual([
      `${list}&filter=ended%3Dfalse`,
      "/api/v1/machines/-/history?pageSize=500&filter=open%3Dtrue%20AND%20latest%3Dtrue",
      "/api/v1/machines?view=FULL&pageSize=25",
      "/api/v1/board",
      "/api/v1/machines/board/drawing",
    ]);
    expect(read.tasks.items).toEqual([]);
    const first = asked.length;
    const after = await later(since, () => asked.push("jobs"));
    expect(asked.slice(first)).toEqual([
      `${list}&filter=${encodeURIComponent(`completedOn >= "${since}"`)}`,
      `${list}&filter=${encodeURIComponent(`archivedOn >= "${since}"`)}`,
      "jobs",
      "/api/v1/milestones?pageSize=250&filter=closed%3Dfalse",
    ]);
    expect(after.tasks.items.map((t) => t.id)).toEqual(["PROJ-2"]);
  });

  it("asks for the open Tasks' machine rows alone, every page of them, each holding the key of its Task", async () => {
    const { ask, asked } = fake();
    const read = await whole(ask);

    expect(asked.filter((url) => /\/history/.test(url))).toEqual([
      "/api/v1/machines/-/history?pageSize=500&filter=open%3Dtrue%20AND%20latest%3Dtrue",
      "/api/v1/machines/-/history?pageSize=500&filter=open%3Dtrue%20AND%20latest%3Dtrue&pageToken=m",
    ]);
    const at = { machine: "build", model: "", state: "a", from: null, active: 1 };
    expect(read.tasks.machineTasks).toEqual([
      { ...at, id: "PROJ-6", task: "PROJ-6", title: "PROJ-6" },
      { ...at, id: "PROJ-7", task: "PROJ-7", title: "PROJ-7" },
    ]);
  });

  it("orders the machines the Board first then by name without a locale compare, whose first call builds a collator on a cold page", async () => {
    const { ask } = fake();
    const compared = vi.spyOn(String.prototype, "localeCompare");
    const read = await whole(ask);

    expect(read.board.machines.map((m) => m.name)).toEqual(["board", "in-progress", "qa"]);
    expect(compared).not.toHaveBeenCalled();
    compared.mockRestore();
  });

  it("settles each archived done Task the two lists name once, and draws one no one archived as a card", async () => {
    const gone = summary("PROJ-2", "done", { completeTime: 40, archiveTime: 41, milestone: "m-1" }),
      kept = summary("PROJ-3", "done", { completeTime: 40, milestone: "m-1" });
    const { ask } = fake({
      completedOn: [gone, kept],
      archivedOn: [gone, summary("PROJ-4", "ready")],
    });
    const read = await whole(ask);

    expect(read.tasks.settled.map((s) => [s.id, s.at, s.milestone])).toEqual([["PROJ-2", 40, "m-1"]]);
    expect(read.tasks.items.map((t) => [t.id, t.milestone?.key])).toEqual([["PROJ-3", "m-1"]]);
  });

  it("draws a task finished an hour ago with and without an archive time, the archived one settled as done", async () => {
    const hourAgo = Date.now() / 1000 - 3600;
    const ended = (key: string, archiveTime: number | null) =>
      summary(key, "done", { completeTime: hourAgo, archiveTime });
    const { ask } = fake({ completedOn: [ended("PROJ-2", hourAgo), ended("PROJ-3", null)] });
    const { ask: none } = fake({ archivedOn: [ended("PROJ-2", hourAgo)] });
    const read = await whole(async <T>(url: string) => (url.includes("archivedOn") ? none<T>(url) : ask<T>(url)));

    expect(read.tasks.settled.map((s) => [s.id, s.state, s.at])).toEqual([["PROJ-2", "done", hourAgo]]);
    expect(read.tasks.items.map((t) => t.id)).toEqual(["PROJ-3"]);
  });

  it("is refused without the board's machine, rather than drawing a Board with no place for a Task", async () => {
    const { ask } = fake();
    const none: Ask = async <T>(url: string) =>
      url.startsWith("/api/v1/machines?") ? ({ machines: [], nextPageToken: "" } as T) : ask<T>(url);
    await expect(starRead(none, kanbanReads(none))).rejects.toThrow("board's machine");
  });

  it("is refused when a later page of machine definitions goes unanswered, rather than drawing without them", async () => {
    const { ask } = fake();
    const cut: Ask = async <T>(url: string) => (url.includes("pageToken=") ? undefined : ask<T>(url));
    await expect(starRead(cut, kanbanReads(cut))).rejects.toThrow("no answer:");
  });

  it("reads every machine definition from the full list, each page of it, none by name, and the Board's drawing alone", async () => {
    const { ask, asked } = fake();
    const read = await whole(ask);

    expect(read.board.machines.map((m) => m.name)).toEqual(["board", "in-progress", "qa"]);
    expect(asked.filter((url) => /\/machines(\/(?!-)|\?|$)/.test(url))).toEqual([
      "/api/v1/machines?view=FULL&pageSize=25",
      "/api/v1/machines/board/drawing",
      "/api/v1/machines?view=FULL&pageSize=25&pageToken=n",
    ]);
  });
});

describe("the In Progress level", () => {
  const card = (id: string, phase: string | null, over: object = {}) =>
    ({ id, state: "in_progress", stored: { phase, substate: "triage" }, ...over }) as unknown as RawTask;

  it("places each working Task in its phase, with the lens states of its latest round start for one in qa", async () => {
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
      "in-progress",
    );

    expect(model.layout).toEqual(DRAWINGS["in-progress"]!["levels" as never]);
    expect(asked.filter((url) => url.endsWith("/drawing"))).toEqual(["/api/v1/machines/in-progress/drawing"]);
    expect(model.lenses).toEqual(["ux"]);
    expect(model.tasks).toEqual([
      { id: "PROJ-1", phase: "qa", lenses: { ux: "PASS" } },
      { id: "PROJ-2", phase: "build", lenses: null },
    ]);
    expect(asked.filter((url) => url.includes("filter=taskId"))).toEqual([
      "/api/v1/machines/qa/history?pageSize=500&filter=taskId%3DPROJ-1",
    ]);
  });

  /** The level where `[board] phase_machine` declares `phase`, of a Board that links `children`, and the drawings read for it. */
  async function declaring(phase: string | null, children: object[], working: string | null = "in_progress") {
    const { ask, asked } = fake();
    const linked: Ask = async <T>(url: string) => {
      const read = await ask<T>(url);
      const list = (read as { machines?: { name: string }[] }).machines;
      return list ? ({ ...read, machines: list.map((m) => (m.name === "board" ? { ...m, children } : m)) } as T) : read;
    };
    const machines = kanbanReads(linked);
    await machines.every();
    const model = await progressRead(linked, machines, [card("PROJ-2", "build")], working, phase);
    return { model, drawings: asked.filter((url) => url.endsWith("/drawing")) };
  }
  const EMPTY = { layout: [], lenses: [], tasks: [] };
  const phases = { machine: "in-progress", state: "in_progress", exits: { shipped: "CUT" } };

  it.each([
    ["links another machine first and under the working state", [{ ...phases, machine: "qa" }, phases]],
    ["links another machine alone", [{ ...phases, machine: "qa" }]],
  ])("draws the declared phase machine where the Board %s, reading its drawing alone", async (_, children) => {
    const { model, drawings } = await declaring("in-progress", children);

    expect(model.layout).toEqual(DRAWINGS["in-progress"]!["levels" as never]);
    expect(model.tasks.map((t) => t.phase)).toEqual(["build"]);
    expect(drawings).toEqual(["/api/v1/machines/in-progress/drawing"]);
  });

  it.each([
    ["the Board declares no phase machine", null, "in_progress"],
    ["the Board names itself, whose levels are the Board's own", "board", "in_progress"],
    ["the machine declared is not served", "gone", "in_progress"],
    ["no State plays the working part", "in-progress", null],
  ])("is empty and reads no drawing when %s", async (_, phase, working) => {
    expect(await declaring(phase, [phases], working)).toEqual({ model: EMPTY, drawings: [] });
  });

  it("is empty when the declared machine's drawing has no levels", async () => {
    expect((await declaring("qa", [phases])).model).toEqual(EMPTY);
  });
});

describe("a ledger's rows", () => {
  it("are what moved since the oldest kept finish, and each finished Task that last moved before it, in one read more", async () => {
    const asked: string[] = [];
    const ask: Ask = async <T>(url: string) => {
      asked.push(decodeURIComponent(url).split("filter=")[1]!);
      const id = url.includes("taskId") ? "PROJ-3" : "PROJ-2";
      return v1History([{ machine: "build", id, state: "a", active: 1 }]) as T;
    };

    const rows = await wholeRows(ask, ["build"], 0, ["PROJ-2", "PROJ-3", "PROJ-4"]);

    expect(rows.map((r) => r.id)).toEqual(["PROJ-2", "PROJ-3"]);
    expect(asked).toEqual([
      'occurredOn >= "1970-01-01T00:00:00.000Z" AND latest=true',
      "taskId=PROJ-3 OR taskId=PROJ-4 AND latest=true",
    ]);
  });
});
