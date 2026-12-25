import { beforeEach, describe, expect, it, vi } from "vitest";
// the In Progress level and a skill's steps as the server lays them out
import layouts from "./fixtures/progress-layout.json";
import suns from "./fixtures/sun-layouts.json";
import type { Snapshot } from "../api";
import type { Galaxy, Pt, Scene } from "./scene";
import { laidOut, machine } from "../tests/sceneFixtures";

// transit.ts keeps its dots between frames, so each case loads it afresh
let T: typeof import("./transit"), sc: typeof import("./scene"), sky: typeof import("./sky");
beforeEach(async () => {
  vi.resetModules();
  [T, sc, sky] = await Promise.all([import("./transit"), import("./scene"), import("./sky")]);
});

const FRAME = 1 / 60;
const dist = (a: Pt, b: Pt) => Math.hypot(a.x - b.x, a.y - b.y);
const link = (state: string, to: string) => ({ state, machine: to, exits: {}, when: "", parent: "" });

/** In Progress, or with `skill` that skill's steps under Deliver, with one task on the sun `at`. */
function level(at: string, skill?: "cr-triage"): Scene {
  const steps = suns.steps["cr-triage"][0].states.map((s) => s.id);
  const snap = {
    graphs: ["board"],
    dags: [],
    domains: [],
    settled: {},
    error: null,
    now: 0,
    progress: { layout: layouts },
    suns,
    roles: { working: "in_progress" },
    flows: [
      {
        name: "board",
        agents: [
          {
            id: "PROJ-1",
            title: "t",
            state: "in_progress",
            model: "",
            labels: [],
            stored: skill ? { phase: "deliver", substate: at } : { phase: at, substate: null },
            skill: skill ? { name: skill } : null,
          },
        ],
        machine: machine(["ready", "in_progress"], { submachines: [link("in_progress", "in-progress")] }),
      },
      {
        name: "in-progress",
        parent: null,
        agents: [],
        machine: machine(["build", "qa", "deliver", "review_fix"], { submachines: [link("deliver", "cr-triage")] }),
      },
      { name: "cr-triage", agents: [], machine: machine(steps) },
    ],
  } as unknown as Snapshot;
  const S = sky.merge(laidOut(snap)),
    moves = new sky.Moves();
  moves.observe(S, 0);
  const ctx = { S, moves, W: 1920, H: 1080, T: 0, scale: 100 };
  return skill
    ? sc.build({ ...ctx, phase: "deliver" }, { kind: "machine", flow: skill })
    : sc.build(ctx, { kind: "state", id: "in_progress" });
}
/** One frame: the renderer puts the dot on its orbit, then the glides place it. */
function frame(scene: Scene, t: number) {
  for (const k of scene.tasks) {
    const a = k.a0 + k.w * t;
    [k.x, k.y] = [k.host.x + Math.cos(a) * k.R, k.host.y + Math.sin(a) * k.R];
  }
  return T.placeDots(scene, t);
}
/** The dot's places over the glide from its sun to `to`, once it has settled on the first. */
function glide(scene: Scene, to: string, each: (t: number) => void = () => {}) {
  const [k] = scene.tasks,
    way: (Pt & { alpha?: number; moving: boolean })[] = [];
  for (let t = 0; t < 1; t += FRAME) frame(scene, t);
  k.host = scene.galaxies[to];
  for (let t = 1; t < 40; t += FRAME) {
    const busy = frame(scene, t);
    way.push({ x: k.x, y: k.y, alpha: k.alpha, moving: k.moving });
    each(t);
    if (!busy) break;
  }
  return way;
}
/** How far `p` lies off everything the level draws a glide on: its suns' rings and the lines between them. */
const off = (scene: Scene, p: Pt) =>
  Math.min(
    ...Object.values(scene.galaxies).map((g) => Math.abs(dist(g, p) - g.edge)),
    ...scene.bEdges.flatMap((e) => Array.from({ length: 401 }, (_, i) => dist(sc.bez(e.p0!, e.c!, e.p1!, i / 400), p))),
  );

/** Where each comet's head glowed: `draw` paints this frame's tails on a canvas that records them. */
function glow(scene: Scene) {
  const heads: Pt[] = [],
    cx = new Proxy(
      {},
      {
        get: (_, p) =>
          p === "createRadialGradient"
            ? (x: number, y: number) => (heads.push({ x, y }), { addColorStop() {} })
            : () => {},
        set: () => true,
      },
    ) as unknown as CanvasRenderingContext2D;
  return { heads, draw: () => T.drawTails({ cx, ZS: 1 } as never, scene) };
}

describe("the glide between two suns", () => {
  it("rides the line at 98 px a second, never jumping, to its orbit round the new sun", () => {
    const scene = level("build"),
      way = glide(scene, "qa"),
      steps = way.slice(1).map((p, i) => dist(p, way[i]));

    expect(way.length).toBeGreaterThan(30);
    expect(Math.max(...steps)).toBeLessThan(98 / 60 + 0.2);
    const [k] = scene.tasks;
    expect(dist(k, scene.galaxies.qa)).toBeCloseTo(k.R);
    expect([k.moving, k.alpha]).toEqual([false, 1]);
  });

  it("glows only on a drawn ring or line, never over the open space between a sun's ring and its orbiting dots", () => {
    const scene = level("build"),
      { heads, draw } = glow(scene);

    glide(scene, "qa", draw);

    expect(heads.length, "the move glowed somewhere along its way").toBeGreaterThan(0);
    expect(heads.filter((h) => off(scene, h) > 2)).toEqual([]);
  });

  it.each([
    ["before it reaches the ring", 2, 0],
    ["after its slot on the sun it was bound for moves", 30, Math.PI],
  ])("keeps the glow on the lines when the sun changes again %s", (_name, frames, turned) => {
    const scene = level("build"),
      { heads, draw } = glow(scene),
      [k] = scene.tasks;
    for (let t = 0; t < 1; t += FRAME) frame(scene, t);
    k.host = scene.galaxies.qa;
    let t = 1;
    for (let i = 0; i < frames; i++) frame(scene, (t += FRAME));
    k.a0 += turned;
    frame(scene, (t += FRAME));
    k.host = scene.galaxies.deliver;
    while (frame(scene, (t += FRAME)) && t < 40) draw();

    expect(heads.length, "the second move glowed somewhere along its way").toBeGreaterThan(0);
    expect(heads.filter((h) => off(scene, h) > 2)).toEqual([]);
  });

  it("rides the one line of a two-way pair either way", () => {
    const [from, to] = ["fix_verified", "fix_resolved"];
    for (const [a, b] of [
      [from, to],
      [to, from],
    ]) {
      const scene = level(a, "cr-triage");
      expect((scene.tasks[0].host as Galaxy).id).toBe(a);
      expect(
        glide(scene, b).some((p) => p.moving),
        `${a} to ${b}`,
      ).toBe(true);
    }
  });

  it("fades out where it stood and in where it goes when no line joins the two suns", () => {
    const scene = level("build"),
      way = glide(scene, "review_fix");

    expect(way.some((p) => p.moving)).toBe(false);
    expect(Math.min(...way.map((p) => p.alpha ?? 1))).toBeLessThan(0.1);
    expect(way.at(-1)!.alpha).toBe(1);
  });

  it("after a resync, stands where the sky now puts it, gliding nothing", () => {
    const scene = level("build"),
      [k] = scene.tasks;
    frame(scene, 0);
    // the tab is hidden, or another view is shown, while the task moves on
    k.host = scene.galaxies.qa;
    T.resyncDots();

    expect(frame(scene, 60), "still animating").toBe(false);
    expect([k.moving, dist(k, scene.galaxies.qa)]).toEqual([false, expect.closeTo(k.R)]);
  });
});
