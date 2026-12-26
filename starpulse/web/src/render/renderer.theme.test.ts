// @vitest-environment jsdom
// The night sky is the canvas element's own background, so a frame clears the canvas and does not shade the sky again, and a theme change
// reaches it through the page's color variables.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Snapshot } from "../api";
import { applyTheme } from "../features/admin/theme/apply";
import { BUILTIN, SLATE, build } from "../features/admin/theme/scheme";
import { HudStore } from "./hud";

const push = vi.hoisted(() => ({ snapshot: null as null | ((s: Snapshot) => void) }));

vi.mock("../api/pageStream", async (original) => ({
  ...(await original<typeof import("../api/pageStream")>()),
  openStream: (handlers: { snapshot: (s: Snapshot) => void }) => {
    push.snapshot = handlers.snapshot;
    return { close: vi.fn(), wantJobs: vi.fn(), wantRows: vi.fn(), view: vi.fn(), whole: vi.fn() };
  },
}));
vi.mock("./fonts", () => ({
  loadFonts: () => Promise.resolve(),
  loadLateFonts: () => Promise.resolve(),
}));

/** A Board of one state: the canvas is painted only once there is a map. */
const BOARD: Snapshot = {
  graphs: ["board"],
  flows: [
    {
      name: "board",
      agents: [],
      machine: { states: [{ id: "ready", name: "ready", initial: true, final: false }], transitions: [] },
    },
  ],
  dags: [],
  domains: [],
  cues: [],
  settled: {},
  error: null,
  now: 1_700_000_000,
};

/** Canvas 2D that counts the clears it is asked for. */
function stubContext(cv: HTMLCanvasElement) {
  const store: Record<string, unknown> = {},
    clears = { n: 0 };
  const cx = new Proxy({} as Record<string, unknown>, {
    get: (_, p: string) => {
      if (p in store) return store[p];
      if (p === "canvas") return cv;
      if (p === "clearRect") return () => void clears.n++;
      if (p === "createLinearGradient" || p === "createRadialGradient") return () => ({ addColorStop() {} });
      if (p === "measureText") return (s: string) => ({ width: String(s).length * 6 });
      return () => {};
    },
    set: (_, p: string, v) => ((store[p] = v), true),
  }) as unknown as CanvasRenderingContext2D;
  // every canvas: the still parts of the map are saved on one of their own
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(cx);
  return clears;
}

describe("the night sky after a theme change", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    document.body.innerHTML = `<canvas id="c"></canvas><div id="tip"></div><div id="panel"></div><nav id="crumb"></nav>`;
    Object.defineProperty(HTMLElement.prototype, "offsetWidth", { configurable: true, get: () => 0 });
    Object.defineProperty(HTMLElement.prototype, "offsetHeight", { configurable: true, get: () => 0 });
    vi.stubGlobal("devicePixelRatio", 1);
    vi.stubGlobal("innerWidth", 880);
    vi.stubGlobal("innerHeight", 700);
  });
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
    document.body.innerHTML = "";
  });

  it("is the canvas's own background, sized once, and a frame only clears the canvas", async () => {
    applyTheme(build(BUILTIN.starpulse, SLATE).t);
    const { renderer } = await import("./renderer");
    const cv = document.getElementById("c") as HTMLCanvasElement;
    const clears = stubContext(cv);
    const r = renderer(cv, new HudStore(), {
      tip: document.getElementById("tip")!,
      panel: document.getElementById("panel")!,
    });
    r.start();
    await vi.advanceTimersByTimeAsync(0);
    push.snapshot!(BOARD);
    await vi.advanceTimersByTimeAsync(2000);
    const sky = cv.style.getPropertyValue("--sky");
    expect(sky).toMatch(/^[\d.]+px$/);
    const drawn = clears.n;
    expect(drawn).toBeGreaterThan(0);

    applyTheme(build(BUILTIN.starpulse, { ...SLATE, bg0: SLATE.bg1, bg1: SLATE.stack }).t);
    await vi.advanceTimersByTimeAsync(2000);
    expect(clears.n).toBeGreaterThan(drawn);
    expect(cv.style.getPropertyValue("--sky")).toBe(sky);
    r.stop();
  });
});
