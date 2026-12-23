// @vitest-environment jsdom
// The Star Map's first frame draws without the branches and DAG hangars, which come in the next. And it shows the sky as it stands when it is seen again: the branches drew no frame while the tab was hidden, another view was
// shown or the stream dropped, so the first Board frame after places every dot where the sky now puts it instead of playing the steps it missed.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { held } from "../tests/ledgerOf";
import type { RawTask, Snapshot } from "../api";
import { laidOut } from "../tests/sceneFixtures";
// the In Progress level as the server lays it out
import layouts from "./fixtures/progress-layout.json";
import { HudStore } from "./hud";
import type { Probe } from "./rendererTypes";
import type { Scene } from "./scene";

const push = vi.hoisted(() => ({
  opened: 0,
  closed: 0,
  handlers: null as null | { snapshot: (s: Snapshot) => void; live: (on: boolean) => void },
}));
const log = vi.hoisted(() => [] as string[]);
const laid = vi.hoisted(() => ({ scene: null as Scene | null }));
vi.mock("./scene", async (actual) => {
  const real = await actual<typeof import("./scene")>();
  return { ...real, build: (...a: Parameters<typeof real.build>) => (laid.scene = real.build(...a)) };
});
vi.mock("./dagTies", async (actual) => {
  const real = await actual<typeof import("./dagTies")>();
  return { ...real, boardTies: (...a: Parameters<typeof real.boardTies>) => (log.push("ties"), real.boardTies(...a)) };
});

vi.mock("../api/stream", async (original) => ({
  ...(await original<typeof import("../api/stream")>()),
  openStream: (handlers: { snapshot: (s: Snapshot) => void; live: (on: boolean) => void }) => {
    push.handlers = handlers;
    push.opened++;
    return {
      close: () => void push.closed++,
      wantJobs: vi.fn(),
      wantRows: vi.fn(),
      view: vi.fn(),
      wantProgress: vi.fn(),
    };
  },
}));
vi.mock("./fonts", () => ({
  loadFonts: () => Promise.resolve(),
  loadLateFonts: () => Promise.resolve(),
}));
vi.mock("./transit", async (actual) => {
  const real = await actual<typeof import("./transit")>();
  return {
    ...real,
    placeBranches: (...a: Parameters<typeof real.placeBranches>) => (log.push("place"), real.placeBranches(...a)),
    resyncBranches: () => (log.push("resync"), real.resyncBranches()),
  };
});

const machine = (ids: string[]) =>
  held({
    states: ids.map((id, i) => ({ id, name: id, initial: i === 0, final: false })),
    transitions: [],
  });
const task = (id: string, state: string): RawTask => ({ id, title: id, state, model: "standard", labels: [] });
const snap = (state: string): Snapshot =>
  laidOut({
    graphs: ["board"],
    flows: [{ name: "board", agents: [task("TASK-1", state)], machine: machine(["ready", "in_progress", "review"]) }],
    dags: [],
    domains: [],
    cues: [],
    settled: {},
    error: null,
    now: 1_700_000_000,
  });

/** Canvas 2D that accepts every call the Board's layout and frames make. */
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
  // every canvas: a second frame at the same view keeps its still sky on one of its own
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(cx);
}

let hidden = false;
const setHidden = (on: boolean) => {
  hidden = on;
  document.dispatchEvent(new Event("visibilitychange"));
};
/** Let the page draw its frames, then hand back what the branches were asked to do meanwhile. */
const frames = async () => {
  log.length = 0;
  await vi.advanceTimersByTimeAsync(200);
  return log.filter((e) => e !== "ties");
};

beforeEach(() => {
  vi.useFakeTimers();
  push.handlers = null;
  push.opened = push.closed = 0;
  hidden = false;
  Object.defineProperty(document, "hidden", { configurable: true, get: () => hidden });
  document.body.innerHTML = `<canvas id="c"></canvas><div id="tip"></div><div id="panel"></div><nav id="crumb"></nav>`;
  Object.defineProperty(HTMLElement.prototype, "offsetWidth", { configurable: true, get: () => 200 });
  Object.defineProperty(HTMLElement.prototype, "offsetHeight", { configurable: true, get: () => 800 });
  vi.stubGlobal("devicePixelRatio", 1);
  vi.stubGlobal("innerWidth", 1400);
  vi.stubGlobal("innerHeight", 900);
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  document.body.innerHTML = "";
  localStorage.clear();
});

describe("the Star Map's first frame", () => {
  /** The page opened on `snapshot`: what its first frame asked for and how its branch riders stood in it, then everything by the frames after. */
  async function opened(snapshot: Snapshot) {
    const { renderer } = await import("./renderer");
    const { ADMIN_DEFAULTS } = await import("../features/admin/adminPrefs");
    const cv = document.getElementById("c") as HTMLCanvasElement;
    stubContext(cv);
    const alphas = () => laid.scene!.tasks.filter((k) => k.h).map((k) => k.alpha);
    let first = { log: [] as string[], alphas: [] as (number | undefined)[] };
    const drawn = () => (first = { log: [...log], alphas: alphas() });
    // motion off paces frames a second apart: the second one must not wait for that
    const r = renderer(
      cv,
      new HudStore(),
      { tip: document.getElementById("tip")!, panel: document.getElementById("panel")! },
      () => ({ ...ADMIN_DEFAULTS, motion: false }),
      drawn,
    );
    r.start();
    await vi.advanceTimersByTimeAsync(700);
    log.length = 0;
    push.handlers!.snapshot(snapshot);
    await vi.advanceTimersByTimeAsync(50);
    r.stop();
    return { first, log: [...log], alphas: alphas() };
  }

  it("draws the Board without its DAG hangars and adds them in the next frame", async () => {
    const { first, log: after } = await opened(snap("in_progress"));
    expect(first.log).not.toContain("place");
    expect(first.log).not.toContain("ties");
    expect(after).toContain("place");
    expect(after).toContain("ties");
  });

  it("draws the In Progress level without its branches, whose tasks wait unseen, and adds them in the next frame", async () => {
    localStorage.setItem("fv.path", JSON.stringify([{ kind: "board" }, { kind: "state", id: "in_progress" }]));
    const rider = {
      ...task("TASK-1", "in_progress"),
      stored: { phase: "build", substate: "mockup" },
      skill: { name: "ui-design" },
    };
    const {
      first,
      log: after,
      alphas,
    } = await opened(
      laidOut({
        ...snap("in_progress"),
        flows: [
          { name: "board", agents: [rider], machine: machine(["ready", "in_progress", "review"]) },
          { name: "ui-design", agents: [], machine: machine(["canvas", "mockup"]) },
        ],
        roles: { working: "in_progress", lanes: ["ready", "in_progress", "review"] },
        progress: { layout: layouts },
      } as unknown as Snapshot),
    );
    expect(first.alphas).toEqual([0]);
    expect(first.log).not.toContain("place");
    expect(after).toContain("place");
    expect(alphas).toEqual([1]);
  });
});

describe("the Star Map seen again", () => {
  async function open() {
    const { renderer } = await import("./renderer");
    const cv = document.getElementById("c") as HTMLCanvasElement;
    stubContext(cv);
    const r = renderer(cv, new HudStore(), {
      tip: document.getElementById("tip")!,
      panel: document.getElementById("panel")!,
    });
    r.start();
    await vi.advanceTimersByTimeAsync(0);
    push.handlers!.snapshot(snap("ready"));
    await frames();
    return r;
  }

  it("plays a move made while it is watched", async () => {
    const r = await open();
    push.handlers!.snapshot(snap("in_progress"));
    const did = await frames();
    expect(did).toContain("place");
    expect(did).not.toContain("resync");
    r.stop();
  });

  it("keeps the HUD and kanban current while the tab is hidden, on the one stream", async () => {
    const hud = new HudStore();
    const { renderer } = await import("./renderer");
    const cv = document.getElementById("c") as HTMLCanvasElement;
    stubContext(cv);
    const r = renderer(cv, hud, { tip: document.getElementById("tip")!, panel: document.getElementById("panel")! });
    r.start();
    await vi.advanceTimersByTimeAsync(0);
    push.handlers!.snapshot(snap("ready"));
    await frames();
    const laneOf = () => hud.get().cards?.find((c) => c.id === "TASK-1")?.lane;
    await vi.dynamicImportSettled();
    push.handlers!.snapshot(snap("ready"));
    await vi.advanceTimersByTimeAsync(50);
    expect(laneOf()).toBe("ready");
    setHidden(true);
    push.handlers!.snapshot(snap("review"));
    await vi.advanceTimersByTimeAsync(50);
    expect(laneOf()).toBe("review"); // current before the tab is shown again
    setHidden(false);
    expect([push.opened, push.closed]).toEqual([1, 0]);
    r.stop();
  });

  it("places what changed while the tab was hidden as it stands, replaying none of it on return", async () => {
    const r = await open();
    setHidden(true);
    push.handlers!.snapshot(snap("in_progress"));
    push.handlers!.snapshot(snap("review"));
    setHidden(false);
    const did = await frames();
    expect(did.indexOf("resync")).toBeGreaterThanOrEqual(0);
    expect(did.indexOf("resync")).toBeLessThan(did.indexOf("place"));
    // the sky after it plays its moves again
    push.handlers!.snapshot(snap("in_progress"));
    expect(await frames()).not.toContain("resync");
    r.stop();
  });

  it("lands a fit asked for behind another view on the canvas's fit when it is shown, not the fit at the click", async () => {
    const r = await open();
    const states = () => (window as unknown as { flowProbe: () => Probe }).flowProbe().states;
    const fitted = states();
    r.show(false);
    vi.stubGlobal("innerHeight", 500);
    dispatchEvent(new Event("resize"));
    r.fitView(); // the navigator's click asks for the fit before the canvas is shown
    vi.stubGlobal("innerHeight", 900);
    dispatchEvent(new Event("resize"));
    r.show(true);
    await vi.advanceTimersByTimeAsync(1000);
    expect(states()).toEqual(fitted);
    r.stop();
  });

  it("times a fly-to it shows, and none asked for behind another view", async () => {
    vi.stubGlobal("__boot", { faroUrl: "/faro" });
    const sent: string[] = [];
    (await import("../shared/timings")).sendThrough((name) => sent.push(name));
    const r = await open();
    sent.length = 0;
    r.fitView();
    await vi.advanceTimersByTimeAsync(100);
    expect(sent).toEqual(["fly_to"]);
    r.show(false);
    r.fitView();
    await vi.advanceTimersByTimeAsync(100);
    expect(sent).toEqual(["fly_to"]);
    r.stop();
  });

  it("places what changed behind another view as it stands when the Star Map is shown again", async () => {
    const r = await open();
    r.show(false);
    push.handlers!.snapshot(snap("in_progress"));
    push.handlers!.snapshot(snap("review"));
    expect(await frames()).not.toContain("place");
    r.show(true);
    const did = await frames();
    expect(did[0]).toBe("resync");
    expect(did).toContain("place");
    r.stop();
  });

  it("places the Star Map's sky as it stands when it is handed over after the Kanban's was held", async () => {
    const r = await open();
    r.show(false);
    r.follow("kanban");
    push.handlers!.snapshot(snap("in_progress"));
    r.show(true);
    r.follow("star-map");
    await frames(); // the frame back draws the Board held from the Kanban's read
    push.handlers!.snapshot(snap("review")); // the Star Map's read, handed over
    const did = await frames();
    expect(did.indexOf("resync")).toBeGreaterThanOrEqual(0);
    expect(did.indexOf("resync")).toBeLessThan(did.indexOf("place"));
    r.stop();
  });

  /** The Kanban's read, which asks for no layout: the sky it merges to places no state and no task. */
  const kanban = (state: string): Snapshot => {
    const { layout: _, ...sky } = snap(state);
    return sky as Snapshot;
  };

  it("keeps the map it drew until its own read is handed, while the HUD follows the Kanban's", async () => {
    const hud = new HudStore();
    const { renderer } = await import("./renderer");
    const cv = document.getElementById("c") as HTMLCanvasElement;
    stubContext(cv);
    const r = renderer(cv, hud, { tip: document.getElementById("tip")!, panel: document.getElementById("panel")! });
    r.start();
    await vi.advanceTimersByTimeAsync(0);
    push.handlers!.snapshot(snap("in_progress"));
    await frames();
    await vi.dynamicImportSettled();
    // the states a click reaches, and the tasks of the level as last laid out
    const drawn = () =>
      [
        (window as unknown as { flowProbe: () => Probe }).flowProbe().targets.map((t) => t.name),
        laid.scene!.tasks.length,
      ] as const;
    const map = drawn();
    expect(map).toEqual([["ready", "in_progress", "review", "TASK-1"], 1]);
    r.show(false);
    r.follow("kanban");
    push.handlers!.snapshot(kanban("review"));
    await vi.advanceTimersByTimeAsync(50);
    expect(hud.get().cards?.find((c) => c.id === "TASK-1")?.lane).toBe("review");
    r.show(true);
    expect(drawn()).toEqual(map); // shown again before the page points the stream back
    r.follow("star-map");
    dispatchEvent(new Event("resize")); // a layout during the wait is the map's too
    await frames();
    expect(drawn()).toEqual(map);
    const next = snap("in_progress");
    push.handlers!.snapshot({
      ...next,
      flows: [{ ...next.flows[0], agents: [task("TASK-1", "in_progress"), task("TASK-2", "in_progress")] }],
    });
    await frames();
    expect(drawn()[1]).toBe(2);
    r.stop();
  });

  it("places what changed while another level was open as it stands on returning to the Board", async () => {
    const r = await open();
    r.go([{ kind: "board" }, { kind: "state", id: "in_progress" }]);
    await frames();
    push.handlers!.snapshot(snap("in_progress"));
    push.handlers!.snapshot(snap("review"));
    expect(await frames()).not.toContain("place");
    r.go([{ kind: "board" }]);
    const did = await frames();
    expect(did.indexOf("resync")).toBeGreaterThanOrEqual(0);
    expect(did.indexOf("resync")).toBeLessThan(did.indexOf("place"));
    r.stop();
  });

  /** A window that is visible and blurred but paints no frames (an occluded or throttled one): the stream stays open and `document.hidden` stays false. */
  function stallFrames() {
    const real = globalThis.requestAnimationFrame,
      held: FrameRequestCallback[] = [];
    let stalled = true;
    vi.stubGlobal("requestAnimationFrame", (cb: FrameRequestCallback) =>
      stalled ? (held.push(cb), held.length) : real(cb),
    );
    return () => {
      stalled = false;
      for (const cb of held.splice(0)) real(cb);
    };
  }

  it("places the moves a visible but frameless window banked as they stand, not as a burst", async () => {
    const r = await open();
    const resume = stallFrames();
    window.dispatchEvent(new Event("blur"));
    await vi.advanceTimersByTimeAsync(1500);
    push.handlers!.snapshot(snap("in_progress"));
    await vi.advanceTimersByTimeAsync(1500);
    push.handlers!.snapshot(snap("review"));
    await vi.advanceTimersByTimeAsync(12_000);
    expect(document.hidden).toBe(false);
    log.length = 0;
    resume();
    window.dispatchEvent(new Event("focus"));
    const did = await frames();
    expect(did.indexOf("resync")).toBeGreaterThanOrEqual(0);
    expect(did.indexOf("resync")).toBeLessThan(did.indexOf("place"));
    r.stop();
  });

  it("places what a dropped stream missed as it stands, from the reconnect's snapshot", async () => {
    const r = await open();
    push.handlers!.live(false);
    push.handlers!.snapshot(snap("review"));
    const did = await frames();
    expect(did.indexOf("resync")).toBeGreaterThanOrEqual(0);
    expect(did.indexOf("resync")).toBeLessThan(did.indexOf("place"));
    r.stop();
  });
});
