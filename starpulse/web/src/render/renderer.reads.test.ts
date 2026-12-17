// @vitest-environment jsdom
// The Star Map's first read holds only what the Board draws: a level on a machine asks the stream for its rows when it opens, and a task asks
// for its whole trail when it is hovered or clicked, and its Detail when it is clicked.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Machine, RawTask, Snapshot } from "../api";
import { HudStore } from "./hud";
import { BOARD } from "./levels";

const push = vi.hoisted(() => ({ handlers: null as null | { snapshot: (s: Snapshot) => void; live: (on: boolean) => void }, wantRows: null as unknown as (m: string) => void, wantTrace: null as unknown as (t: string) => void }));

vi.mock("../api/stream", async (original) => ({
  ...(await original<typeof import("../api/stream")>()),
  openStream: (handlers: { snapshot: (s: Snapshot) => void; live: (on: boolean) => void }) => {
    push.handlers = handlers;
    return { close: vi.fn(), wantJobs: vi.fn(), view: vi.fn(), wantProgress: vi.fn(), wantRows: push.wantRows, wantTrace: push.wantTrace };
  },
}));
vi.mock("./fonts", () => ({
  loadFonts: () => Promise.resolve(),
  loadLateFonts: () => Promise.resolve(),
}));
const machine = (ids: string[]): Machine => ({
  states: ids.map((id, i) => ({ id, name: id, initial: i === 0, final: false })),
  transitions: [],
});
const task = (id: string, state: string): RawTask => ({ id, title: id, state, model: "standard", labels: [] });
const place = (id: string, x: number) => ({ id, x, y: 320, r: 40, R: 90, lines: [{ text: id, size: 13, y: -2, sub: false }, { text: "1", size: 11, y: 13, sub: true }] });
/** A Board whose Review state opens the ci machine, with one task in Review. */
const SNAP = {
  graphs: ["board", "ci"],
  flows: [
    { name: "board", agents: [task("TASK-1", "review")], machine: { ...machine(["ready", "review"]), submachines: [{ state: "review", machine: "ci", when: "" }] } },
    { name: "ci", parent: null, agents: [], machine: machine(["opened", "passing"]) },
  ],
  roles: { ready: "ready", review: "review" },
  dags: [], domains: [], cues: [], settled: {}, error: null, now: 1_700_000_000,
  layout: [{ lines: 1, shape: 1400 / 900, width: 1000, height: 640, zoom: 1, states: [place("ready", 250), place("review", 750)], paths: [] }],
} as unknown as Snapshot;

function stubContext(cv: HTMLCanvasElement) {
  const store: Record<string, unknown> = {};
  const cx = new Proxy({} as Record<string, unknown>, {
    get: (_, p: string) => {
      if (p in store) return store[p];
      if (p === "canvas") return cv;
      if (p === "createRadialGradient" || p === "createLinearGradient") return () => ({ addColorStop() {} });
      if (p === "measureText") return (s: string) => ({ width: String(s).length * 6 });
      return () => {};
    },
    set: (_, p: string, v) => ((store[p] = v), true),
  }) as unknown as CanvasRenderingContext2D;
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(cx);
}

describe("the Star Map's later reads", () => {
  const fetches: string[] = [];
  beforeEach(() => {
    vi.useFakeTimers();
    push.handlers = null;
    push.wantRows = vi.fn();
    push.wantTrace = vi.fn();
    fetches.length = 0;
    vi.stubGlobal("fetch", (url: string) => {
      fetches.push(String(url));
      return Promise.resolve(Response.json({ record: {}, planRevisions: 0, moves: [], machineTasks: [{ machine: "ci", state: "passing", steps: 2, active: 1 }], spend: null, incident: null }));
    });
    document.body.innerHTML = `<canvas id="c"></canvas><div id="tip"></div><div id="panel"></div><aside id="rail"></aside><nav id="crumb"></nav>`;
    Object.defineProperty(HTMLElement.prototype, "offsetWidth", { configurable: true, get: () => 200 });
    Object.defineProperty(HTMLElement.prototype, "offsetHeight", { configurable: true, get: () => 800 });
    vi.stubGlobal("devicePixelRatio", 1);
    vi.stubGlobal("innerWidth", 1400);
    vi.stubGlobal("innerHeight", 900);
    localStorage.clear();
    history.replaceState(null, "", "/");
    vi.resetModules();
  });
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
    document.body.innerHTML = "";
  });

  async function open() {
    const { renderer } = await import("./renderer");
    const cv = document.getElementById("c") as HTMLCanvasElement;
    stubContext(cv);
    const r = renderer(cv, new HudStore(), { tip: document.getElementById("tip")!, panel: document.getElementById("panel")! });
    r.start();
    await vi.advanceTimersByTimeAsync(0);
    push.handlers!.snapshot(SNAP);
    await vi.advanceTimersByTimeAsync(200);
    return r;
  }

  it("reads no level's rows on the Board, and the rows of the machine a level opens when it opens", async () => {
    const r = await open();
    expect(push.wantRows).not.toHaveBeenCalled();
    r.go([...BOARD, { kind: "state", id: "review" }]);
    expect(push.wantRows).toHaveBeenCalledWith("ci");
    r.stop();
  });

  it("reads a task's whole trail when it is hovered", async () => {
    const r = await open();
    expect(push.wantTrace).not.toHaveBeenCalled();
    r.spot({ kind: "task", id: "TASK-1", lane: "review" });
    await vi.advanceTimersByTimeAsync(100);
    expect(push.wantTrace).toHaveBeenCalledWith("TASK-1");
    r.stop();
  });

  it("reads a clicked task's Detail and lists the machines it holds from it", async () => {
    const r = await open();
    r.openTask("TASK-1");
    await vi.advanceTimersByTimeAsync(100);
    expect(push.wantTrace).toHaveBeenCalledWith("TASK-1");
    expect(fetches.filter((u) => u.includes("/api/tasks/"))).toEqual(["/api/tasks/TASK-1"]);
    expect(document.getElementById("panel")!.textContent).toContain("ci · passing");
    r.stop();
  });

  it("says the machines are being read until the Detail lands, and that they could not be read when it fails", async () => {
    let answer: (r: Response) => void = () => {};
    vi.stubGlobal("fetch", () => new Promise<Response>((go) => (answer = go)));
    const r = await open();
    r.openTask("TASK-1");
    await vi.advanceTimersByTimeAsync(0);
    const cell = () => document.querySelector("#panel .machines")!.textContent;
    expect(cell()).toBe("reading…");
    answer(new Response("{}", { status: 500 }));
    await vi.advanceTimersByTimeAsync(100);
    expect(cell()).toBe("could not be read");
    r.stop();
  });
});
