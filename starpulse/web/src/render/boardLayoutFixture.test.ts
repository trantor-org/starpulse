import { describe, expect, it } from "vitest";
import { build, Drawn, routed, sample, sunTexts, tally, type Galaxy, type Scene } from "./scene";
import { daily } from "./sky";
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
/** Each Board path's bends as the route search lays them over the places, with every state's drawn edge at the full band round it: the one the server holds. */
const routes = (scene: Scene, transitions: { source: string; target: string }[]) => {
  const gs = Object.values(scene.galaxies).map((g): Galaxy => ({ ...g, edge: g.R + 4 })), by = new Map(gs.map((g) => [g.id, g]));
  const pairs = [...new Map(transitions.map((t) => [`${t.source}>${t.target}`, t])).values()], drawn = new Drawn(), there = new Map<string, ReturnType<typeof routed>>();
  return pairs.flatMap(({ source, target }) => {
    const a = by.get(source), b = by.get(target);
    if (!a || !b || a === b) return [];
    const dx = b.x - a.x, dy = b.y - a.y, L = Math.hypot(dx, dy), both = transitions.some((t) => t.source === target && t.target === source);
    const side = both ? (source < target ? 1 : -1) * 0.11 : 0, gathers = b.final && !both && new Set(transitions.filter((t) => t.target === b.id && t.source !== b.id).map((t) => t.source)).size > 1;
    const c0 = gathers ? { x: a.x + dx * 0.15, y: b.y } : { x: (a.x + b.x) / 2 - (dy / L) * L * side, y: (a.y + b.y) / 2 + (dx / L) * L * side };
    const back = there.get(`${target}>${source}`), r = back ? { p0: back.p1, c: back.c, p1: back.p0 } : routed(a, b, c0, gs, drawn, { x: scene.w, y: scene.h - 40 });
    there.set(`${source}>${target}`, r);
    if (!back) drawn.add(sample(r, 30));
    return [{ source, target, bends: [r.p0, r.c, r.p1].map((p) => ({ x: round(p.x), y: round(p.y) })) }];
  });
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
      const scene = build({ ...sky, scale: 150 }, { kind: "board" });
      // each sun's text as the layout reserves it: the longest count it can read, at the largest Admin text size
      const unit = scene.labelScale! * scene.px!, text = (id: string) => {
        const st = m.states.find((s) => s.id === id)!, held = sunTexts(st.name, tally({ n: 9999, today: daily(st) ? 9998 : undefined, subs: sky.S.subs[id] ?? [] }));
        return (held.find((t) => t.r * unit <= scene.galaxies[id].r + 1e-6)?.lines ?? []).map((l) => ({ text: l.text, size: round(l.size * unit), y: round(l.y * unit), sub: l.sub }));
      };
      return {
        name,
        canvas: { w: W, h: H },
        machine: {
          states: m.states.map(({ id, name: label, initial, final }) => ({ id, name: label, initial, final })),
          transitions: m.transitions.map(({ source, target }) => ({ source, target })),
          mainLine: m.mainLine ?? null,
          tiers: m.tiers ?? null,
          submachines: (m.submachines ?? []).map(({ state, machine }) => ({ state, machine })),
        },
        layout: {
          zoom: round((0.94 * W) / scene.w),
          sky: { w: round(scene.w), h: round(scene.h) },
          states: Object.fromEntries(Object.entries(scene.galaxies).map(([id, g]) => [id, { x: round(g.x), y: round(g.y), r: round(g.r), R: round(g.R), lines: text(id) }])),
          paths: routes(scene, m.transitions),
        },
      };
    });

    await expect(`${JSON.stringify(cases, null, 2)}\n`).toMatchFileSnapshot(FIXTURE);
  });
});
