// @vitest-environment jsdom
// A state with no lifecycle machine opens as a small sun: a task pinned there is traced by its Board history, along the paths the level draws.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Machine, Snapshot } from "../api";
import { laidOut } from "../tests/sceneFixtures";
import { HudStore } from "./hud";
import type { Probe } from "./rendererTypes";

const push = vi.hoisted(() => ({ snapshot: null as null | ((s: Snapshot) => void) }));

vi.mock("../api/stream", async (original) => ({
  ...(await original<typeof import("../api/stream")>()),
  openStream: (handlers: { snapshot: (s: Snapshot) => void }) => {
    push.snapshot = handlers.snapshot;
    return { close: vi.fn(), wantJobs: vi.fn(), view: vi.fn() };
  },
}));
vi.mock("./fonts", () => ({ loadFonts: () => Promise.resolve(), loadLateFonts: () => Promise.resolve() }));

const NOW = 1_700_000_000;
const STATES = ["ready", "in_progress", "review", "done"];
// review both enters Done and takes a reopened task back, as the real Board's neighbours do
const machine: Machine = {
  states: STATES.map((id, i) => ({ id, name: id, initial: i === 0, final: id === "done" })),
  transitions: ["ready>in_progress", "in_progress>review", "review>in_progress", "review>done", "in_progress>done", "done>review"]
    .map((t) => t.split(">")).map(([source, target]) => ({ source, target, event: `${source}_${target}` })),
};
const snap = laidOut({
  graphs: ["board"],
  flows: [{ name: "board", agents: [], machine }],
  dags: [],
  domains: [],
  cues: [],
  settled: { "TASK-9": { state: "done", at: NOW - 60, created: null, title: "Finished", model: "@agent-standard-high" } },
  error: null,
  now: NOW,
});
/** The task's whole walk, reopened twice: hops 6, 8 and 10 enter Done, hops 7 and 9 leave it; 9 and 10 by no declared transition. */
const lanePath = ["ready", "in_progress", "review", "in_progress", "review", "done", "review", "done", "ready", "done"]
  .map((to, i, all) => ({ at: NOW - 700 + i * 60, from: i ? all[i - 1] : null, to }));

/** Canvas 2D that accepts every call the frames make and keeps, since the last reset, where on screen each string was written and the ends of each gradient line. */
function stubContext(cv: HTMLCanvasElement) {
  const written: { s: string; x: number }[] = [], lines: number[][] = [], store: Record<string, unknown> = {};
  let [scale, left] = [1, 0];
  const cx = new Proxy({} as Record<string, unknown>, {
    get: (_, p: string) => {
      if (p in store) return store[p];
      if (p === "canvas") return cv;
      // the trace saves the transform, draws its veil and puts it back
      if (p === "setTransform") return (a: number | DOMMatrix, _b: number, _c: number, _d: number, e: number) => void ([scale, left] = typeof a === "number" ? [a, e] : [a.a, a.e]);
      if (p === "fillText") return (s: string, x: number) => written.push({ s: String(s), x: scale * x + left });
      if (p === "createLinearGradient") return (x0: number, _y0: number, x1: number) => (lines.push([x0, x1]), { addColorStop() {} });
      if (p === "createRadialGradient") return () => ({ addColorStop() {} });
      if (p === "measureText") return (s: string) => ({ width: String(s).length * 6 });
      if (p === "getTransform") return () => ({ a: scale, e: left });
      return () => {};
    },
    set: (_, p: string, v) => ((store[p] = v), true),
  }) as unknown as CanvasRenderingContext2D;
  // every canvas, the ones a level transition snapshots into too
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(cx);
  return { written, lines };
}

describe("a task pinned inside a state with no lifecycle machine", () => {
  const asked: { query: string; variables: { machine?: string } }[] = [];
  beforeEach(() => {
    vi.useFakeTimers();
    vi.setSystemTime(NOW * 1000);
    asked.length = 0;
    push.snapshot = null;
    document.body.innerHTML = `<canvas id="c"></canvas><div id="tip"></div><div id="panel"></div><nav id="crumb"></nav>`;
    vi.stubGlobal("devicePixelRatio", 1);
    vi.stubGlobal("innerWidth", 1000);
    vi.stubGlobal("innerHeight", 900);
    vi.stubGlobal("fetch", async (_: string, init: RequestInit) => {
      const body = JSON.parse(String(init.body));
      asked.push(body);
      // the server's answer for a machine it does not know
      const answer = body.variables.machine === undefined ? { data: { task: { lanePath } } } : { errors: [{ message: `unknown machine ${body.variables.machine}` }] };
      return { ok: true, json: async () => answer };
    });
  });
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
    document.body.innerHTML = "";
  });

  it("lists its Board history and lights the hops into and out of the state, numbers on screen, asking for no machine", async () => {
    const { renderer } = await import("./renderer");
    const cv = document.getElementById("c") as HTMLCanvasElement, panel = document.getElementById("panel")!;
    const { written, lines } = stubContext(cv);
    const r = renderer(cv, new HudStore(), { tip: document.getElementById("tip")!, panel });
    r.start();
    await vi.advanceTimersByTimeAsync(0);
    push.snapshot!(snap);
    await vi.advanceTimersByTimeAsync(2000);
    r.go([{ kind: "board" }, { kind: "state", id: "done" }]);
    await vi.advanceTimersByTimeAsync(2000);

    written.length = lines.length = 0;
    r.openTask("TASK-9");
    await vi.advanceTimersByTimeAsync(2000);

    expect(asked.filter((q) => q.variables.machine !== undefined)).toEqual([]);
    expect(panel.textContent).not.toContain("history unavailable");
    expect(panel.querySelector("#trace-slot")!.textContent).toContain("review");
    const badges = written.filter((w) => /^\d+( · \d+)*$/.test(w.s) && ["3 · 5", "4", "6 · 8", "7", "9", "10"].includes(w.s));
    expect([...new Set(badges.map((b) => b.s))].sort()).toEqual(["10", "6 · 8", "7", "9"]);
    const { w } = (window as unknown as { flowProbe: () => Probe }).flowProbe().canvas;
    expect(badges.filter((b) => !(b.x >= 0 && b.x <= w))).toEqual([]);
    // each path shades from its own start to its own end: only the hop back out to the undeclared state runs leftwards
    expect(lines.filter(([x0, x1]) => x0 > x1)).toHaveLength(1);
    r.stop();
  });
});
