import { describe, expect, it } from "vitest";
import { build } from "./scene";
import { savedBoardSky } from "../tests/sceneFixtures";
import type { Snapshot } from "../api";

/** Where the Board's layout lives for the Python producer to check itself against: each case's machine and canvas, and the layout the page makes of them. */
const FIXTURE = "../../../../tests/fixtures/board/board_layouts.json";
const DEFAULT_TIERS = [["new"], ["ready", "waiting"], ["needs_attention"], ["in_progress"], ["review"], ["done", "archived"]];
const round = (n: number) => Math.round(n * 1000) / 1000;
const titled = (snap: Snapshot) => {
  for (const st of snap.flows[0].machine.states) st.name = st.id.split("_").map((w) => w[0].toUpperCase() + w.slice(1)).join(" ");
};
const tiered = (snap: Snapshot) => {
  titled(snap);
  snap.flows[0].machine.tiers = DEFAULT_TIERS;
};
const withMachines = (snap: Snapshot) => {
  tiered(snap);
  snap.flows[0].machine.submachines = ["in_progress", "review"].map((state) => ({ state, machine: `${state}-flow`, exits: {}, parent: "board", when: "" }));
  for (const { machine } of snap.flows[0].machine.submachines) {
    snap.graphs.push(machine);
    snap.flows.push({ name: machine, agents: [], machine: { states: [{ id: "a", name: "a", initial: true, final: false }, { id: "b", name: "b", initial: false, final: true }], transitions: [{ source: "a", target: "b", event: "GO" }] } });
  }
};
const CASES: [string, number, number, (snap: Snapshot) => void][] = [
  ["tiers, wide", 1920, 1080, tiered],
  ["tiers, small laptop", 1366, 768, tiered],
  ["tiers, ultrawide", 3440, 1440, tiered],
  ["tiers, tall", 700, 1400, tiered],
  ["tiers, machines under two states", 1920, 1080, withMachines],
  ["no tiers, the Board's own columns", 1920, 1080, titled],
];

describe("the Board layout fixture", () => {
  it("holds each case's machine and canvas with the layout the page makes", async () => {
    const cases = CASES.map(([name, W, H, patch]) => {
      const sky = savedBoardSky(W, H, patch), m = sky.S.flows.board.machine;
      const scene = build({ ...sky, scale: 100 }, { kind: "board" });
      const at = (s: typeof scene) => ({ w: s.w, h: s.h, states: Object.fromEntries(Object.entries(s.galaxies).map(([id, g]) => [id, [g.x, g.y, g.r, g.R].map(round)])) });
      return {
        name,
        canvas: { w: W, h: H },
        machine: {
          states: m.states.map(({ id, name: label, final }) => ({ id, name: label, final })),
          transitions: m.transitions.map(({ source, target }) => ({ source, target })),
          mainLine: m.mainLine ?? null,
          tiers: m.tiers ?? null,
          submachines: (m.submachines ?? []).map(({ state, machine }) => ({ state, machine })),
        },
        layout: { zoom: round((0.94 * W) / scene.w), sky: { w: round(scene.w), h: round(scene.h) }, states: Object.fromEntries(Object.entries(at(scene).states).map(([id, [x, y, r, R]]) => [id, { x, y, r, R }])) },
      };
    });

    await expect(`${JSON.stringify(cases, null, 2)}\n`).toMatchFileSnapshot(FIXTURE);
  });
});
