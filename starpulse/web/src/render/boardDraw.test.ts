// @vitest-environment jsdom
// The Board's drawing takes every color from the theme tokens: with a stubbed token set applied, what it paints is that set's colors, and
// none of the colors it once hard-coded.
import { afterEach, describe, expect, it } from "vitest";
import capture from "./fixtures/events-snapshot.json";
import type { Snapshot } from "../api";
import { applyTheme } from "../features/admin/theme/apply";
import { BUILTIN, SLATE, build as buildTheme } from "../features/admin/theme/scheme";
import { boardDraw, orbiterLook } from "./boardDraw";
import { boardTies } from "./dagTies";
import { drawing, type DrawCtx } from "./draw";
import { paintLog, rgbOf } from "./paintLog";
import { MUTED } from "./palette";
import { build, type Scene } from "./scene";
import { merge, Moves, type Move } from "./sky";
import { laidOut } from "../tests/sceneFixtures";

const snap = capture as unknown as Snapshot;
const base = buildTheme(BUILTIN.starpulse, SLATE).t;
/** A token set of colors no drawing used to hard-code: every token its own, none a mix of two others. */
const stub = Object.fromEntries(
  Object.keys(base).map((k, i) => [k, "#" + [40 + ((i * 53) % 180), 40 + ((i * 97) % 180), 40 + ((i * 29) % 180)].map((n) => n.toString(16).padStart(2, "0")).join("")]),
);
/** What the Board used to paint with before it read the tokens, as "r,g,b". */
const LEGACY = [
  "#94a3b8", "#c084fc", "#d8c8f5", "#5eead4", "#a78bfa", "#cfd9ea", "#f5f3ff", "#c4b5fd", "#e879f9", "#dbe4f3", "6,10,20", "10,14,26",
].map((c) => (c.startsWith("#") ? rgbOf(c) : c));

function paint(level: Parameters<typeof build>[1], pick: (sc: Scene) => unknown = () => null) {
  const S = merge(laidOut(snap)), moves = new Moves(), T = snap.now ?? 0;
  moves.observe(S, T);
  const sc = build({ S, moves, W: 1920, H: 1080, T, scale: 100 }, level);
  const { cx, seen } = paintLog(), hover = pick(sc);
  const dc = { cx, K: 1, ZS: 1, clock: 1, scale: 100, hover } as DrawCtx;
  const io = {
    S, scene: sc, T, moves, liveTasks: new Set<string>(), hotEdge: new Set<string>(), events: () => [], moving: () => [], sized: (_k: string, r: number) => r,
    sourceOf: () => undefined, ties: () => boardTies(sc, S, 1), heldRows: () => [], focused: () => undefined,
  };
  const b = boardDraw(dc, drawing(dc), io);
  b.drawStill();
  b.drawTies();
  b.drawStateLinks();
  b.drawSun();
  b.drawPlanets();
  b.drawTasks();
  b.drawMachineEdges(sc.mEdges);
  b.drawStates(sc.mStates, true);
  b.drawMachineTasks();
  b.drawStars();
  return seen;
}

/** Every color the Board, a sun's level, and the levels with tasks and machines paint. */
const everything = () => new Set(["new", "in_progress", "review"].flatMap((id) => [...paint({ kind: "state", id })]).concat([...paint({ kind: "board" })]));

afterEach(() => applyTheme(base));

describe("the Board's drawing", () => {
  it("paints none of its old hard-coded colors under a stubbed token set", () => {
    applyTheme(stub);
    const seen = everything();
    expect(seen.size).toBeGreaterThan(5);
    for (const c of LEGACY) expect(seen.has(c), c).toBe(false);
  });

  it("paints a hangar's name and a sun's core in the stubbed tokens", () => {
    applyTheme(stub);
    const seen = everything();
    expect(seen.has(rgbOf(stub["agent-hi"]))).toBe(true); // a sun's pale core
    expect(seen.has(rgbOf(stub["ink-2"]))).toBe(true); // a hangar's and a label's ink
  });

  it("draws an unfinished or unknown DAG run in the muted role", () => {
    applyTheme(stub);
    expect(MUTED).toBe(stub.slate);
    expect([orbiterLook("queued").color, orbiterLook("nope").color]).toEqual([stub.slate, stub.slate]);
  });
});

describe("the saved picture's key", () => {
  function rig() {
    const S = merge(laidOut(snap)), moves = new Moves(), T = snap.now ?? 0;
    moves.observe(S, T);
    const scene = () => build({ S, moves, W: 1920, H: 1080, T, scale: 100 }, { kind: "board" });
    const dc = { cx: paintLog().cx, K: 1, ZS: 1, clock: 1, scale: 100, hover: null as DrawCtx["hover"] };
    const moving: string[] = [];
    const io = {
      S, scene: scene(), T, moves, liveTasks: new Set<string>(), hotEdge: new Set<string>(), events: () => [], moving: (flow: string) => moving.filter((f) => f === flow).map(() => ({}) as Move),
      sized: (_k: string, r: number) => r, sourceOf: () => undefined, ties: () => boardTies(scene(), S, 1), heldRows: () => [], focused: () => undefined,
    };
    // the captured board holds no Board edge and no lifecycle moon, so the rig adds one of each
    io.scene.bEdges.push({ source: "new", target: "review" } as Scene["bEdges"][number]);
    io.scene.moons.push({ name: "build" } as Scene["moons"][number]);
    const b = boardDraw(dc, drawing(dc), io);
    let first = b.stillKey();
    const mark = () => void (first = b.stillKey());
    const holds = () => {
      const now = b.stillKey();
      return now.length === first.length && now.every((v, i) => Object.is(v, first[i]));
    };
    return { dc, io, moving, scene, mark, holds };
  }

  it("holds while the clock runs and nothing it draws changes", () => {
    const { dc, io, holds } = rig();
    dc.clock = 9;
    io.T += 60;
    io.hotEdge = new Set();
    expect(holds()).toBe(true);
  });

  it("holds while the pointer rests on one thing, though each hit test wraps it anew", () => {
    const { dc, io, mark, holds } = rig(), o = Object.values(io.scene.galaxies)[0];
    dc.hover = { kind: "galaxy", o } as DrawCtx["hover"];
    mark();
    dc.hover = { kind: "galaxy", o } as DrawCtx["hover"];
    expect(holds()).toBe(true);
  });

  it.each<[string, (r: ReturnType<typeof rig>) => void]>([
    ["a Board edge turns hot", ({ io }) => (io.hotEdge = new Set(["board:new>review"]))],
    ["a moon's machine starts moving", ({ moving }) => moving.push("build")],
    ["the pointer lands on a galaxy", ({ dc, io }) => (dc.hover = { kind: "galaxy", o: Object.values(io.scene.galaxies)[0] } as DrawCtx["hover"])],
    ["the scene is laid out again", ({ io, scene }) => (io.scene = scene())],
    ["new data arrives", ({ io }) => (io.S = { ...io.S })],
    ["the type scale changes", ({ dc }) => (dc.scale = 120)],
  ])("changes when %s", (_name, change) => {
    const r = rig();
    change(r);
    expect(r.holds()).toBe(false);
  });
});
