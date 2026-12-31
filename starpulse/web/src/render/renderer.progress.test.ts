// @vitest-environment jsdom
// The Board's working state opens as the In Progress level: every path into it (a click, the address, the tab's last level) draws the phases as suns and asks for the level's model once.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Machine, RawTask, Snapshot } from "../api";
import { ADMIN_DEFAULTS, type AdminPrefs } from "../features/admin/adminPrefs";
import { HudStore } from "./hud";
import { BOARD } from "./levels";
import { orbiterLook } from "./boardDraw";
import type { Renderer } from "./rendererTypes";

const push = vi.hoisted(() => ({
  handlers: null as null | { snapshot: (s: Snapshot) => void; live: (on: boolean) => void },
  wantProgress: null as unknown as () => void,
  wantSuns: null as unknown as (machine: string) => void,
}));

vi.mock("../api/pageStream", async (original) => ({
  ...(await original<typeof import("../api/pageStream")>()),
  openStream: (handlers: { snapshot: (s: Snapshot) => void; live: (on: boolean) => void }) => {
    push.handlers = handlers;
    return {
      close: vi.fn(),
      wantJobs: vi.fn(),
      wantRows: vi.fn(),
      view: vi.fn(),
      whole: vi.fn(),
      wantProgress: push.wantProgress,
      wantSuns: push.wantSuns,
      wantTrace: vi.fn(),
    };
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
const at = (x: number, y: number) => ({ x, y });
const place = (id: string, name: string, x: number, y: number) => ({
  id,
  x,
  y,
  r: 40,
  R: 90,
  lines: [
    { text: name, size: 13, y: -2, sub: false },
    { text: "0", size: 11, y: 13, sub: true },
  ],
});
/** The level the server lays out for the two phases, as it sends it. */
const PROGRESS = {
  layout: [
    {
      lines: 1,
      shape: 1400 / 900,
      width: 1000,
      height: 640,
      zoom: 1.3,
      states: [place("build", "Build", 250, 320), place("qa", "QA", 750, 320)],
      paths: [{ source: "build", target: "qa", bends: [at(250, 320), at(500, 300), at(750, 320)] }],
      edges: [
        {
          side: "entry",
          state: "ready",
          name: "Ready",
          phase: "build",
          bends: [at(0, 320), at(100, 320), at(200, 320)],
        },
      ],
    },
  ],
  lenses: [],
  tasks: [],
};
/** A Board whose In Progress state opens the in-progress machine, holding one task per given state, the working ones in the phase named after their state. */
const snap = (...states: string[]): Snapshot =>
  ({
    graphs: ["board", "in-progress"],
    flows: [
      {
        name: "board",
        agents: states.map((s, i) => ({
          ...task("TASK-" + (i + 1), s.split(":")[0]),
          stored: { phase: s.split(":")[1] ?? null, substate: null },
        })),
        machine: {
          ...machine(["ready", "in_progress", "review"]),
          submachines: [{ state: "in_progress", machine: "in-progress", when: "" }],
        },
      },
      { name: "in-progress", parent: null, agents: [], machine: machine(["build", "qa"]) },
    ],
    roles: { working: "in_progress", ready: "ready" },
    dags: [],
    domains: [],
    cues: [],
    settled: {},
    error: null,
    now: 1_700_000_000,
    progress: PROGRESS,
  }) as unknown as Snapshot;

/** Each frame clears the canvas with one clearRect, so this counts the frames drawn. */
const frames = { n: 0 };
/** The arcs stroked and line segments drawn while `recording`, with the stroke colour each was drawn in; `path` holds the arcs of the path being built. */
const drawn: { call: string; args: number[]; stroke: string }[] = [],
  path: number[][] = [];
let recording = false;
/** The text written on the canvas while `recording`. */
const written = new Set<string>();

/** Canvas 2D that accepts every call the Board's layout and frames make. */
function stubContext(cv: HTMLCanvasElement) {
  const store: Record<string, unknown> = {};
  const cx = new Proxy({} as Record<string, unknown>, {
    get: (_, p: string) => {
      if (p in store) return store[p];
      if (p === "canvas") return cv;
      if (p === "createRadialGradient" || p === "createLinearGradient") return () => ({ addColorStop() {} });
      if (p === "clearRect") return () => void frames.n++;
      if (p === "fillText") return (s: string) => void (recording && written.add(String(s)));
      if (p === "beginPath") return () => void (path.length = 0);
      if (p === "arc") return (...args: number[]) => void path.push(args);
      if (p === "stroke")
        return () =>
          recording && path.forEach((args) => drawn.push({ call: "arc", args, stroke: String(store.strokeStyle) }));
      if (recording && ["lineTo", "bezierCurveTo", "quadraticCurveTo"].includes(p))
        return (...args: number[]) => void drawn.push({ call: p, args, stroke: String(store.strokeStyle) });
      if (p === "measureText")
        return (s: string) => ({
          width: String(s).length * 0.55 * Number(/([\d.]+)px/.exec(String(store.font))?.[1] ?? 11),
        });
      return () => {};
    },
    set: (_, p: string, v) => ((store[p] = v), true),
  }) as unknown as CanvasRenderingContext2D;
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(cx);
}

const IN_PROGRESS = [...BOARD, { kind: "state", id: "in_progress" } as const];
/** The phase suns on screen and the task dots, as the probe reads them. */
const probe = () =>
  (
    window as unknown as {
      flowProbe: () => {
        states: { id: string; x: number; y: number; sun: number }[];
        targets: { name: string; opens: string; x: number; y: number }[];
      };
    }
  ).flowProbe();
/** Each task dot's phase, the nearest sun, and how far it stands from that sun's centre against the sun's radius. */
const dots = () => {
  const { states, targets } = probe();
  return targets
    .filter((x) => x.opens === "panel")
    .map((d) => {
      const [near, dist] = states
        .map((s) => [s, Math.hypot(s.x - d.x, s.y - d.y)] as const)
        .sort((a, b) => a[1] - b[1])[0];
      return [d.name, near.id, dist > near.sun] as const;
    });
};
const REVIEW = [...BOARD, { kind: "state", id: "review" } as const];

describe("the In Progress level", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    push.handlers = null;
    push.wantProgress = vi.fn();
    push.wantSuns = vi.fn();
    document.body.innerHTML = `<canvas id="c"></canvas><div id="tip"></div><div id="panel"></div><nav id="crumb"></nav>`;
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
    history.replaceState(null, "", "/");
  });

  async function open(
    board: Snapshot,
    beforeSnapshot?: (r: Renderer) => void,
    prefs?: () => AdminPrefs,
    onDrawn?: (level: boolean) => void,
  ) {
    const { renderer } = await import("./renderer");
    const cv = document.getElementById("c") as HTMLCanvasElement;
    stubContext(cv);
    const hud = new HudStore();
    const boxes = { tip: document.getElementById("tip")!, panel: document.getElementById("panel")! };
    const r = renderer(cv, hud, boxes, prefs, onDrawn);
    beforeSnapshot?.(r);
    r.start();
    await vi.advanceTimersByTimeAsync(0);
    push.handlers!.snapshot(board);
    await vi.advanceTimersByTimeAsync(200);
    return { r, hud };
  }

  it("opens as a level, and asks the stream for its model", async () => {
    const { r, hud } = await open(snap("ready", "in_progress:build"));
    r.go(IN_PROGRESS);
    expect(hud.get().path).toEqual(IN_PROGRESS);
    expect(push.wantProgress).toHaveBeenCalled();
    expect(probe().states.map((s) => s.id)).toEqual(["build", "qa"]);
    r.stop();
  });

  it.each([
    ["once each", false, ["frame_time", "level_paint"]],
    ["not at all when the page was hidden meanwhile", true, []],
  ])("reports the level's first paint and the move's frame time %s", async (_name, hide, names) => {
    vi.stubGlobal("__boot", { faroUrl: "/faro" });
    const { r } = await open(snap("ready", "in_progress:build"));
    const { sendThrough } = await import("../shared/timings");
    const sent: [string, number][] = [];
    sendThrough((name, ms) => sent.push([name, ms]));
    const hidden = () => {
      if (!hide) return;
      Object.defineProperty(document, "visibilityState", { get: () => "hidden", configurable: true });
      document.dispatchEvent(new Event("visibilitychange"));
      delete (document as { visibilityState?: string }).visibilityState;
    };
    r.go(IN_PROGRESS);
    hidden(); // before the level's first paint
    await vi.advanceTimersByTimeAsync(100);
    hidden(); // and again part way through the move
    await vi.advanceTimersByTimeAsync(1400);
    expect(sent.map(([name]) => name).sort()).toEqual(names);
    for (const [name, ms] of sent) if (name === "frame_time") expect(ms).toBeLessThan(20); // one frame, not the move
    r.stop();
  });

  it("reports no frame time for a move left behind another view", async () => {
    vi.stubGlobal("__boot", { faroUrl: "/faro" });
    const { r } = await open(snap("ready", "in_progress:build"));
    const { sendThrough } = await import("../shared/timings");
    const sent: string[] = [];
    sendThrough((name) => sent.push(name));
    r.go(IN_PROGRESS);
    await vi.advanceTimersByTimeAsync(100);
    r.show(false);
    await vi.advanceTimersByTimeAsync(200);
    r.show(true);
    await vi.advanceTimersByTimeAsync(1400);
    expect(sent).not.toContain("frame_time");
    r.stop();
  });

  it("tells the page's first paint that it shows a level", async () => {
    const drew = vi.fn();
    const { r } = await open(snap("ready"), (r) => r.go(IN_PROGRESS), undefined, drew);
    expect(drew.mock.calls).toEqual([[true]]);
    r.stop();
  });

  it("draws every working task round the sun of its phase, outside the sun", async () => {
    const { r } = await open(snap("ready", "in_progress:build", "in_progress:qa", "in_progress:unheard-of"));
    r.go(IN_PROGRESS);
    await vi.advanceTimersByTimeAsync(700);
    expect(dots()).toEqual([
      ["TASK-2", "build", true],
      ["TASK-4", "build", true],
      ["TASK-3", "qa", true],
    ]);
    r.stop();
  });

  it("moves a task's dot to the sun of its new phase when the Tasks stream changes it, with no reload", async () => {
    const { r } = await open(snap("in_progress:build"));
    r.go(IN_PROGRESS);
    await vi.advanceTimersByTimeAsync(700);
    expect(dots()).toEqual([["TASK-1", "build", true]]);
    push.handlers!.snapshot(snap("in_progress:qa"));
    await vi.advanceTimersByTimeAsync(700);
    expect(
      (window as unknown as { flowProbe: () => { tasks: { moving: boolean }[] } }).flowProbe().tasks[0].moving,
    ).toBe(true); // it rides the flow line between the two suns, as a Board task does
    await vi.advanceTimersByTimeAsync(8000);
    expect(dots()).toEqual([["TASK-1", "qa", true]]);
    r.stop();
  });

  it("makes room for its names when the page's text size arrives after the level is drawn", async () => {
    let scale = ADMIN_DEFAULTS.scale;
    const board = snap("in_progress:build"),
      layout = structuredClone(PROGRESS.layout);
    layout[0].states[1].R = 140;
    layout[0].edges.push({ ...layout[0].edges[0], side: "exit", name: "Needs Attention", phase: "qa" });
    Object.assign(board, { progress: { ...PROGRESS, layout } });
    const { r } = await open(board, undefined, () => ({ ...ADMIN_DEFAULTS, scale }));
    r.go(IN_PROGRESS);
    await vi.advanceTimersByTimeAsync(1500);
    const right = () => probe().states.find((s) => s.id === "qa")!.x,
      before = right();
    scale = 150;
    r.refresh(); // what the page calls when a setting changes
    await vi.advanceTimersByTimeAsync(100);
    const after = right();
    expect(after).toBeLessThan(before);
    await vi.advanceTimersByTimeAsync(1500);
    expect(right()).toBe(after); // taken at once: a second of easing frames would hold back the sidebar beside it
    r.stop();
  });

  it("opens every other level as before", async () => {
    const { r, hud } = await open(snap("in_progress"));
    r.go(REVIEW);
    expect(hud.get().path).toEqual(REVIEW);
    expect(push.wantProgress).not.toHaveBeenCalled();
    r.stop();
  });

  it("opens when the tab last showed the working state", async () => {
    localStorage.setItem("fv.path", JSON.stringify(IN_PROGRESS));
    const { hud, r } = await open(snap("in_progress:build"));
    expect(hud.get().path).toEqual(IN_PROGRESS);
    expect(push.wantProgress).toHaveBeenCalled();
    r.stop();
  });

  it.each(["/?open=in-progress", "/flow/in-progress"])("opens for the deep link %s", async (address) => {
    history.replaceState(null, "", address);
    const { hud, r } = await open(snap("in_progress:build"));
    expect(hud.get().path).toEqual(IN_PROGRESS);
    r.stop();
  });

  describe("the screens below it", () => {
    const CI = [...IN_PROGRESS, { kind: "machine", flow: "ci" } as const];
    const screen = (...states: ReturnType<typeof place>[]) => [{ ...PROGRESS.layout[0], states, paths: [], edges: [] }];
    /** The Board of `snap` with a ci machine declared under In Progress, and that machine's screen read. */
    const board = (): Snapshot => {
      const sky = snap("in_progress:build") as Snapshot,
        [lanes, ...inner] = sky.flows,
        ci = { state: "in_progress", machine: "ci", exits: {}, parent: "board", when: "" },
        submachines = [...lanes.machine.submachines!, ci];
      return {
        ...sky,
        graphs: [...sky.graphs, "ci"],
        flows: [
          { ...lanes, machine: { ...lanes.machine, submachines } },
          ...inner,
          { name: "ci", agents: [], machine: machine(["opened", "running"]) },
        ] as never,
        suns: { ci: screen(place("opened", "Opened", 250, 320), place("running", "Running", 750, 320)) } as never,
      };
    };
    const cv = () => document.getElementById("c") as HTMLCanvasElement;
    /** A click on the sun `id`, then the frames of the fly into what it opens. */
    async function click(id: string) {
      const sun = probe().states.find((s) => s.id === id)!,
        at = { clientX: sun.x + cv().getBoundingClientRect().left, clientY: sun.y, bubbles: true, button: 0 };
      cv().dispatchEvent(new MouseEvent("mousemove", at));
      await vi.advanceTimersByTimeAsync(100); // a click lands on what the last frame found under the pointer
      for (const type of ["mousedown", "mouseup"]) cv().dispatchEvent(new MouseEvent(type, at));
      await vi.advanceTimersByTimeAsync(1500);
    }

    it("are none of its phases': a click on a phase's sun opens nothing", async () => {
      const { r, hud } = await open(board());
      r.go(IN_PROGRESS);
      await vi.advanceTimersByTimeAsync(1500);

      for (const phase of ["build", "qa"]) {
        await click(phase);
        expect(hud.get().path).toEqual(IN_PROGRESS);
      }
      expect(push.wantSuns).not.toHaveBeenCalled();
      r.stop();
    });

    it("are a machine's own, read when it opens, at an address that opens it again", async () => {
      const { r, hud } = await open(board());
      r.go(CI);
      await vi.advanceTimersByTimeAsync(1500);
      expect(hud.get().path).toEqual(CI);
      expect(push.wantSuns).toHaveBeenCalledWith("ci");
      expect(location.search).toBe("?open=ci");
      r.stop();
    });

    it.each([
      ["Escape", () => window.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }))],
      ["right-click", () => cv().dispatchEvent(new MouseEvent("contextmenu", { bubbles: true, cancelable: true }))],
    ])("goes back one screen at a time on %s", async (_, press) => {
      localStorage.setItem("fv.path", JSON.stringify(CI));
      const { r, hud } = await open(board());
      expect(hud.get().path).toEqual(CI);
      for (const above of [IN_PROGRESS, BOARD]) {
        press();
        await vi.advanceTimersByTimeAsync(1500);
        expect(hud.get().path).toEqual(above);
      }
      r.stop();
    });
  });

  describe("the qa sun's lenses", () => {
    const LENSES = ["ux", "ui", "code", "simplify", "contract", "skill"];
    const qa = (id: string, lenses: Record<string, string>) => ({ id, phase: "qa", lenses });
    const board = () =>
      ({
        ...snap("in_progress:qa", "in_progress:qa"),
        progress: {
          ...PROGRESS,
          lenses: LENSES,
          tasks: [
            qa("TASK-1", {
              ux: "PASS",
              ui: "running",
              code: "CHANGES",
              simplify: "queued",
              contract: "skipped",
              skill: "skipped",
            }),
            qa("TASK-2", {
              ux: "running",
              ui: "queued",
              code: "queued",
              simplify: "queued",
              contract: "queued",
              skill: "queued",
            }),
          ],
        },
      }) as unknown as Snapshot;
    /** The frames drawn over `ms`: each arc and line segment in them, and how many frames there were. */
    async function record(ms: number) {
      drawn.length = 0;
      const before = frames.n;
      recording = true;
      try {
        await vi.advanceTimersByTimeAsync(ms);
      } finally {
        recording = false;
      }
      return { drawn: [...drawn], frames: frames.n - before };
    }
    const lensRings = (d: typeof drawn) => d.filter((a) => a.call === "arc" && a.args[2] === 5);
    const lines = (d: typeof drawn) => d.filter((a) => a.call !== "arc").length;
    const colours = async () => {
      const { DAG_COLOR, MUTED, PHASE, rgba } = await import("./draw");
      return {
        running: rgba(PHASE, 0.95),
        queued: rgba(MUTED, 0.6),
        PASS: rgba(DAG_COLOR.SUCCEEDED, 0.6),
        CHANGES: rgba(DAG_COLOR.FAILED, 1),
        skipped: rgba(DAG_COLOR.SKIPPED, 0.6),
      };
    };

    it("turns a lens the DAG orbiter's way while a task's lens runs and leaves the rest grey, with no task's colour at rest", async () => {
      const { r } = await open(board());
      r.go(IN_PROGRESS);
      await vi.advanceTimersByTimeAsync(700);
      const rest = await record(200),
        c = await colours();
      expect(orbiterLook("running").spin).toBe(true); // the animation DagParts' Orb takes from the same function
      expect(new Set(lensRings(rest.drawn).map((a) => a.stroke))).toEqual(new Set([c.running, c.queued])); // ux and ui run, the rest wait
      const spinners = rest.drawn.filter(
        (a) => a.call === "arc" && Math.abs(a.args[4] - a.args[3] - Math.PI / 2) < 1e-9,
      );
      expect(spinners.length).toBe(2 * rest.frames); // the quarter arc, once for each running lens in each frame
      expect(new Set(spinners.map((a) => a.args[3])).size).toBeGreaterThan(1); // and turning
      r.stop();
    });

    it("lights every lens of a hovered qa task in its state, dims the other task and draws no line", async () => {
      const { r } = await open(board());
      r.go(IN_PROGRESS);
      await vi.advanceTimersByTimeAsync(700);
      const rest = await record(200),
        cv = document.getElementById("c") as HTMLCanvasElement;
      const dot = probe().targets.find((t) => t.name === "TASK-1")!;
      cv.dispatchEvent(
        new MouseEvent("mousemove", {
          clientX: dot.x + cv.getBoundingClientRect().left,
          clientY: dot.y,
          bubbles: true,
        }),
      );
      const lit = await record(200),
        c = await colours();
      expect(new Set(lensRings(lit.drawn).map((a) => a.stroke))).toEqual(
        new Set([c.PASS, c.running, c.CHANGES, c.queued, c.skipped]),
      );
      expect(lines(lit.drawn) / lit.frames).toBe(lines(rest.drawn) / rest.frames);
      const { TRACE, rgba } = await import("./draw");
      expect(lit.drawn.filter((a) => a.stroke === rgba(TRACE, 0.9))).toEqual([]); // no ring round the dot
      r.stop();
    });

    it("writes no ring name round the sun and no round on a hovered task's card", async () => {
      const { r } = await open(board());
      r.go(IN_PROGRESS);
      await vi.advanceTimersByTimeAsync(700);
      written.clear();
      await record(200);
      expect(written).toContain("contract"); // the canvas text is being read
      expect([...written].filter((s) => /^r\d\+?$/.test(s))).toEqual([]);
      const cv = document.getElementById("c") as HTMLCanvasElement,
        dot = probe().targets.find((t) => t.name === "TASK-1")!;
      cv.dispatchEvent(
        new MouseEvent("mousemove", {
          clientX: dot.x + cv.getBoundingClientRect().left,
          clientY: dot.y,
          bubbles: true,
        }),
      );
      await vi.advanceTimersByTimeAsync(200);
      const card = document.getElementById("tip")!.textContent;
      expect(card).toContain("TASK-1");
      expect(card).not.toMatch(/round/i);
      r.stop();
    });
  });
});
