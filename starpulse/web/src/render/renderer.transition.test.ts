// @vitest-environment jsdom
// A Board transition arrow is a line, not a link: hovering names its events and clicking it stays on the Board with no panel.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Dag, Machine, Snapshot } from "../api";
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
const machine: Machine = {
  states: ["ready", "review", "done"].map((id, i) => ({ id, name: id, initial: i === 0, final: id === "done" })),
  transitions: [{ source: "ready", target: "review", event: "PR_OPENED" }, { source: "review", target: "done", event: "MERGED" }],
  writers: { MERGED: [{ actor: "ci/apply", trigger: "schedule" }] },
  dagActors: ["ci/apply"],
};
const apply: Dag = {
  name: "ci/apply", status: "succeeded", runId: "", startedAt: "", finishedAt: "", schedule: [], stats: null, rerun: null, startUrl: "", pool: "ci/main", steps: [],
};
const snap = laidOut({
  graphs: ["board"],
  flows: [{ name: "board", agents: [], machine }],
  dags: [apply],
  domains: [],
  cues: [],
  settled: {},
  error: null,
  now: NOW,
});

/** Canvas 2D that accepts every call a frame makes. */
function stubContext(cv: HTMLCanvasElement) {
  const store: Record<string, unknown> = {};
  const cx = new Proxy({} as Record<string, unknown>, {
    get: (_, p: string) => {
      if (p in store) return store[p];
      if (p === "canvas") return cv;
      if (p === "createLinearGradient" || p === "createRadialGradient") return () => ({ addColorStop() {} });
      if (p === "measureText") return (s: string) => ({ width: String(s).length * 6 });
      if (p === "getTransform") return () => ({ a: 1, e: 0 });
      return () => {};
    },
    set: (_, p: string, v) => ((store[p] = v), true),
  }) as unknown as CanvasRenderingContext2D;
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(cx);
}

describe("a Board transition arrow", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    vi.setSystemTime(NOW * 1000);
    push.snapshot = null;
    localStorage.clear();
    document.body.innerHTML = `<canvas id="c"></canvas><div id="tip"></div><div id="panel"></div><nav id="crumb"></nav>`;
    vi.stubGlobal("devicePixelRatio", 1);
    vi.stubGlobal("innerWidth", 1000);
    vi.stubGlobal("innerHeight", 900);
    vi.stubGlobal("fetch", async () => ({ ok: true, json: async () => ({}) }));
  });
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
    document.body.innerHTML = "";
  });

  it("names its events on hover and opens nothing on a click, even with a DAG writing one of them", async () => {
    const { renderer } = await import("./renderer");
    const cv = document.getElementById("c") as HTMLCanvasElement, tip = document.getElementById("tip")!, panel = document.getElementById("panel")!;
    stubContext(cv);
    const r = renderer(cv, new HudStore(), { tip, panel });
    r.start();
    await vi.advanceTimersByTimeAsync(0);
    push.snapshot!(snap);
    await vi.advanceTimersByTimeAsync(2000);
    const probe = () => (window as unknown as { flowProbe: () => Probe }).flowProbe();
    const at = probe().edges!.find((e) => e.s === "review" && e.t === "done")!.pts[10];
    const pointer = { clientX: at.x + cv.getBoundingClientRect().left, clientY: at.y, button: 0, bubbles: true };

    cv.dispatchEvent(new MouseEvent("mousemove", pointer));
    await vi.advanceTimersByTimeAsync(500);
    expect(tip.textContent).toContain("MERGED");
    expect(tip.textContent).not.toContain("Ledger");
    cv.dispatchEvent(new MouseEvent("mousedown", pointer));
    cv.dispatchEvent(new MouseEvent("mouseup", pointer));
    await vi.advanceTimersByTimeAsync(2000);

    expect(probe().path).toBe("board");
    expect(panel.classList.contains("open")).toBe(false);
    r.stop();
  });
});
