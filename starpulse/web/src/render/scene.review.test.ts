import { describe, expect, it } from "vitest";
import { build, edgePaths } from "./scene";
import { merge, Moves } from "./sky";
import { machine, laidOut } from "../tests/sceneFixtures";
import type { ReviewLevel, Snapshot } from "../api";

const at = (x: number, y: number) => ({ x, y });
const line = (
  state: string,
  label: string,
  events: string[],
  into: boolean,
  side: -1 | 1,
  y: number,
  dock: [number, number],
  bend: number,
) => ({ state, label, events, into, side, dock: at(...dock), y, bend });
/** The level the server lays out for the board below, as it sends it. */
const review: ReviewLevel = {
  state: "review",
  width: 940,
  height: 900,
  sun: {
    x: 470,
    y: 580,
    r: 72,
    lines: [
      { text: "Review", size: 14, y: -2, sub: false },
      { text: "0", size: 11, y: 15, sub: true },
    ],
  },
  lines: [
    line("in_progress", "In Progress", ["REVIEW"], true, -1, 600, [382, 590], -0.06),
    line("done", "Done · merged", ["MERGED"], false, 1, 600, [558, 586], 0.06),
    line(
      "in_progress",
      "In Progress · checks red, conflicting, draft, review fix",
      ["SEND_BACK"],
      false,
      -1,
      820,
      [450, 666],
      -0.12,
    ),
    line(
      "needs_attention",
      "Needs attention · closed unmerged, queue drop",
      ["PR_CLOSED_UNMERGED", "DEMOTE"],
      false,
      1,
      820,
      [490, 666],
      0.12,
    ),
  ],
};
const sky = (snap?: Partial<Snapshot>) => {
  const task = (id: string, state: string) => ({ id, title: id, state, model: "", labels: [] });
  const full: Snapshot = {
    graphs: ["board"],
    flows: [
      {
        name: "board",
        agents: [
          task("PROJ-1", "review"),
          task("PROJ-2", "review"),
          task("PROJ-3", "review"),
          task("PROJ-4", "in_progress"),
        ],
        machine: machine(["in_progress", "review", "needs_attention", "done"], {
          transitions: [
            { source: "in_progress", target: "review", event: "REVIEW" },
            { source: "review", target: "done", event: "MERGED" },
            { source: "review", target: "in_progress", event: "SEND_BACK" },
            { source: "review", target: "needs_attention", event: "PR_CLOSED_UNMERGED" },
            { source: "review", target: "needs_attention", event: "DEMOTE" },
          ],
        }),
      },
    ],
    dags: [],
    domains: [],
    settled: {},
    error: null,
    now: 1000,
    review,
    ...snap,
  };
  const S = merge(laidOut(full)),
    moves = new Moves();
  moves.observe(S, 1000);
  return { S, moves, W: 940, H: 900, T: 1000 };
};

describe("the Review level", () => {
  const scene = build(sky(), { kind: "state", id: "review" });

  it("draws one sun and each Review task as a still dot round it", () => {
    expect(scene.sun).toMatchObject({ id: "review", x: 470, y: 580, r: 72, n: 3 });
    expect(scene.tasks.map((t) => [t.id, t.host === scene.sun, t.w])).toEqual([
      ["PROJ-1", true, 0],
      ["PROJ-2", true, 0],
      ["PROJ-3", true, 0],
    ]);
    expect(scene.sun!.text!.map((l) => l.text)).toEqual(["Review", "3"]);
  });

  it("draws no station: no machine, branch or ledger, whatever a task did before", () => {
    expect([scene.machineTasks, scene.bEdges]).toEqual([[], []]);
    expect([scene.galaxies, scene.top, scene.tasks.some((t) => t.h)]).toEqual([{}, undefined, false]);
  });

  it("names its four lines as the server did and runs each from its dock to the edge of the canvas", () => {
    const sc = build(sky(), { kind: "state", id: "review" });
    edgePaths(sc, { k: 1, x: 0 }, 940, (id) => id);
    expect([...sc.entries, ...sc.exits].map((l) => [l.lab!.name, l.p0!.x, l.p1!.x])).toEqual([
      ["In Progress", 0, 382],
      ["Done · merged", 558, 930],
      ["In Progress · checks red, conflicting, draft, review fix", 450, 0],
      ["Needs attention · closed unmerged, queue drop", 490, 930],
    ]);
  });

  it("keeps the Board's own level for a state the server drew no level for", () => {
    const other = build(sky(), { kind: "state", id: "needs_attention" });
    expect(other.sun!.text).toBeUndefined();
  });
});
