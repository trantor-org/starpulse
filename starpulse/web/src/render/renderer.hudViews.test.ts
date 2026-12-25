// @vitest-environment jsdom
// Away-first open (Kanban/DAGs) never paints the canvas, so HUD cards/dagData must load from the first snapshot, not first paint.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { held } from "../tests/ledgerOf";
import type { RawTask, Snapshot } from "../api";
import { HudStore } from "./hud";
import { jobsData } from "../tests/jobsFixtures";

const push = vi.hoisted(() => ({
  snapshot: null as null | ((s: Snapshot) => void),
  build: null as null | ((id: string) => void),
}));

vi.mock("../api/stream", async (original) => ({
  ...(await original<typeof import("../api/stream")>()),
  openStream: (handlers: { snapshot: (s: Snapshot) => void; build: (id: string) => void }) => {
    push.snapshot = handlers.snapshot;
    push.build = handlers.build;
    return { close: vi.fn(), wantJobs: vi.fn(), wantRows: vi.fn(), view: vi.fn(), whole: vi.fn() };
  },
}));
vi.mock("./fonts", () => ({
  loadFonts: () => Promise.resolve(),
  loadLateFonts: () => Promise.resolve(),
}));

const machine = (ids: string[]) =>
  held({
    states: ids.map((id, i) => ({ id, name: id, initial: i === 0, final: false })),
    transitions: [],
  });
const task = (id: string, state: string): RawTask => ({ id, title: id, state, model: "standard", labels: [] });
const snap = (tasks: RawTask[]): Snapshot => ({
  graphs: ["board"],
  flows: [{ name: "board", agents: tasks, machine: machine(["ready", "in_progress", "review"]) }],
  dags: [
    {
      name: "temporal/deliver",
      status: "succeeded",
      runId: "r1",
      startedOn: "",
      finishedOn: "2026-10-11T00:00:00Z",
      schedule: [],
      rerun: null,
      startUrl: "",
      steps: [],
    },
  ],
  domains: [{ name: "Delivery", dags: [{ name: "temporal/deliver" }] }],
  jobs: jobsData({
    now: 0,
    dags: [
      {
        name: "temporal/deliver",
        status: "succeeded",
        runId: "r1",
        startedOn: "",
        finishedOn: "2026-10-11T00:00:00Z",
        schedule: [],
        rerun: null,
        startUrl: "",
        steps: [],
      },
    ],
    domains: [{ name: "Delivery", dags: [{ name: "temporal/deliver" }] }],
  }).model,
  cues: [],
  settled: {},
  error: null,
  now: 1_700_000_000,
});

/** Canvas 2D that accepts every call the Board's first layout makes. */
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
  vi.spyOn(cv, "getContext").mockReturnValue(cx);
}

describe("Kanban and DAGs HUD fields after the first snapshot", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    push.snapshot = null;
    document.body.innerHTML = `<canvas id="c"></canvas><div id="tip"></div><div id="panel"></div><nav id="crumb"></nav>`;
    Object.defineProperty(HTMLElement.prototype, "offsetWidth", { configurable: true, get: () => 200 });
    Object.defineProperty(HTMLElement.prototype, "offsetHeight", { configurable: true, get: () => 800 });
    vi.stubGlobal("devicePixelRatio", 1);
    vi.stubGlobal("innerWidth", 1400);
    vi.stubGlobal("innerHeight", 900);
  });
  afterEach(async () => {
    vi.useRealTimers();
    await vi.dynamicImportSettled(); // a view's code still loading outlives the file's module runner
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
    document.body.innerHTML = "";
  });

  it("fills cards and dagData when the canvas stays away (Kanban/DAGs first)", async () => {
    const { renderer } = await import("./renderer");
    const hud = new HudStore();
    const cv = document.getElementById("c") as HTMLCanvasElement;
    stubContext(cv);
    const tip = document.getElementById("tip") as HTMLElement;
    const panel = document.getElementById("panel") as HTMLElement;

    const r = renderer(cv, hud, { tip, panel });
    r.show(false); // away before any frame: the path ?view=kanban takes
    r.start();
    await vi.advanceTimersByTimeAsync(0);
    await Promise.resolve();

    expect(push.snapshot).toBeTruthy();
    push.snapshot!(snap([task("TASK-1", "ready"), task("TASK-2", "in_progress")]));

    // loadHudViews (dynamic import) then staged publish (two setTimeout(0)s)
    await vi.waitFor(async () => {
      await vi.advanceTimersByTimeAsync(0);
      expect(
        hud
          .get()
          .cards.map((c) => c.id)
          .sort(),
      ).toEqual(["TASK-1", "TASK-2"]);
    });
    expect(hud.get().dagData?.model.rows.map((r) => r.name)).toEqual(["temporal/deliver"]);
    r.stop();
  });

  it("fills an empty board's cards and dagData after the Star Map's first paint, so it can say it is empty", async () => {
    vi.resetModules(); // an earlier test's load of the views would fill them without any paint
    const { renderer } = await import("./renderer");
    const hud = new HudStore();
    const cv = document.getElementById("c") as HTMLCanvasElement;
    stubContext(cv);
    // the Star Map's frames draw on further canvases of their own too
    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(cv.getContext("2d") as never);
    const r = renderer(
      cv,
      hud,
      { tip: document.getElementById("tip") as HTMLElement, panel: document.getElementById("panel") as HTMLElement },
      undefined,
      vi.fn(),
    );
    r.start();
    await vi.advanceTimersByTimeAsync(0);
    await Promise.resolve();

    push.snapshot!(snap([]));

    await vi.waitFor(async () => {
      await vi.advanceTimersByTimeAsync(50);
      expect(hud.get().dagData).not.toBeNull();
    });
    expect(hud.get().cards).toEqual([]);
    r.stop();
  });

  it("keeps the runs feed error out of the header line", async () => {
    const { renderer } = await import("./renderer");
    const hud = new HudStore();
    const cv = document.getElementById("c") as HTMLCanvasElement;
    stubContext(cv);
    const r = renderer(cv, hud, {
      tip: document.getElementById("tip") as HTMLElement,
      panel: document.getElementById("panel") as HTMLElement,
    });
    r.show(false);
    r.start();
    await vi.advanceTimersByTimeAsync(0);
    await Promise.resolve();

    push.snapshot!({ ...snap([task("TASK-1", "ready")]), error: "runs: worker exited" });

    await vi.waitFor(async () => {
      await vi.advanceTimersByTimeAsync(0);
      expect(hud.get().stats).toMatch(/^live · .+ MST$/);
    });
    r.stop();
  });

  it("marks the page's build outdated once the server names a newer one, so an open task can ask for a reload", async () => {
    const { renderer } = await import("./renderer");
    const { pageBuild } = await import("../api/pageBuild");
    const cv = document.getElementById("c") as HTMLCanvasElement;
    stubContext(cv);
    const r = renderer(cv, new HudStore(), {
      tip: document.getElementById("tip") as HTMLElement,
      panel: document.getElementById("panel") as HTMLElement,
    });
    r.show(false);
    r.start();
    await vi.advanceTimersByTimeAsync(0);
    expect(pageBuild.outdated()).toBe(false);

    push.build!("b2");

    expect(pageBuild.outdated()).toBe(true);
    r.stop();
  });
});
