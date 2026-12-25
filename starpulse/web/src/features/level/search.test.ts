import { describe, expect, it } from "vitest";
import type { Tree } from "../../render/levels";
import { search, spotIn, type SpotScene } from "./search";

const tree: Tree = {
  states: ["ready", "in_progress", "review"],
  subs: { in_progress: ["delivery", "review-loop"] },
  children: { delivery: [{ state: "ci", machine: "ci-watch", when: "on push" }] },
};
const sources = {
  tree,
  states: [
    { id: "ready", name: "Ready", count: 3 },
    { id: "in_progress", name: "In progress", count: 2 },
    { id: "review", name: "Review", count: 1 },
  ],
  counts: { delivery: 2, "ci-watch": 1 },
  cards: [
    { id: "TASK-D12", title: "Review the deploy script", lane: "in_progress" },
    { id: "TASK-D7", title: "Ready the hangar", lane: "ready" },
  ],
};

describe("the navigator search", () => {
  it("matches states, machines and tasks in that order, and no DAG", () => {
    const hits = search("review", sources);
    expect(hits.map((h) => `${h.target.kind}:${h.label}`)).toEqual([
      "state:Review",
      "machine:review-loop",
      "task:TASK-D12",
    ]);
  });

  it("finds a task by id or title, ignoring case, and opens a machine at its full path", () => {
    expect(search("task-d12", sources).map((h) => h.label)).toEqual(["TASK-D12"]);
    expect(search("DEPLOY", sources)[0]).toMatchObject({
      label: "TASK-D12",
      sub: "Review the deploy script",
      target: { kind: "task", id: "TASK-D12", lane: "in_progress" },
    });
    const ci = search("ci-watch", sources)[0].target;
    expect(ci.kind === "machine" && ci.path.map((l) => ("flow" in l ? l.flow : "id" in l ? l.id : l.kind))).toEqual([
      "board",
      "in_progress",
      "delivery",
      "ci-watch",
    ]);
  });

  it("lists a flow under two Board states once under each, at that state's path", () => {
    const twice: Tree = {
      states: ["in_progress", "review"],
      subs: { in_progress: ["ci"], review: ["ci"] },
      children: {},
    };
    const hits = search("ci", {
      ...sources,
      tree: twice,
      counts: { ci: 3 },
      hostCounts: { "in_progress/ci": 2, "review/ci": 1 },
    });
    const paths = hits.flatMap((h) =>
      h.target.kind === "machine"
        ? [h.target.path.map((l) => ("flow" in l ? l.flow : "id" in l ? l.id : l.kind)).join("/")]
        : [],
    );
    expect(paths).toEqual(["board/in_progress/ci", "board/review/ci"]);
    expect(hits.map((h) => h.count)).toEqual([2, 1]);
    expect(hits.map((h) => h.sub)).toEqual(["In progress", "Review"]);
  });

  it("opens a phase with skills, and a skill, on the screens their suns open", () => {
    const phased: Tree = {
      states: ["in_progress"],
      subs: { in_progress: ["in-progress"] },
      children: {
        "in-progress": ["build", "qa", "doc-audit"].map((machine) => ({ state: machine, machine, when: "" })),
      },
      chains: { build: [], qa: [], "doc-audit": [] },
      ipState: "in_progress",
      skills: { build: ["doc-audit"] },
    };
    const last = (q: string) => {
      const { target } = search(q, { ...sources, tree: phased, states: [] })[0];
      return target.kind === "machine" ? target.path.slice(2) : null;
    };
    expect(last("build")).toEqual([{ kind: "phase", id: "build" }]);
    expect(last("doc-audit")).toEqual([
      { kind: "phase", id: "build" },
      { kind: "machine", flow: "doc-audit" },
    ]);
    expect(last("qa")).toEqual([{ kind: "machine", flow: "qa" }]);
  });

  it("returns nothing for a blank query", () => {
    expect(search("  ", sources)).toEqual([]);
  });
});

describe("what a search result spotlights on the canvas", () => {
  const galaxy = { id: "ready" },
    body = { id: "TASK-D7", gone: false };
  const board: SpotScene = { galaxies: { ready: galaxy }, sun: null, tasks: [body] };

  it("finds each kind of model the Board draws", () => {
    expect(spotIn(board, { kind: "state", id: "ready" })).toEqual({ kind: "galaxy", o: galaxy });
    expect(spotIn(board, { kind: "task", id: "TASK-D7", lane: "ready" })).toEqual({ kind: "task", o: body });
  });

  it("lights the Board state a machine opens under", () => {
    const machine = {
      kind: "machine" as const,
      flow: "review-loop",
      path: [
        { kind: "board" as const },
        { kind: "state" as const, id: "ready" },
        { kind: "machine" as const, flow: "review-loop" },
      ],
    };
    expect(spotIn(board, machine)).toEqual({ kind: "galaxy", o: galaxy });
  });

  it("finds a state level's sun, a machine's tasks, and nothing for a model the level does not draw", () => {
    const sun = { id: "in_progress" },
      mtask = { id: "TASK-D12", gone: false, machine: "ci" };
    const level: SpotScene = { galaxies: {}, sun, tasks: [mtask] };
    expect(spotIn(level, { kind: "state", id: "in_progress" })).toEqual({ kind: "sun", o: sun });
    expect(spotIn(level, { kind: "task", id: "TASK-D12", lane: "in_progress" })).toEqual({ kind: "mtask", o: mtask });
    expect(spotIn(level, { kind: "state", id: "ready" })).toBeNull();
  });
});
