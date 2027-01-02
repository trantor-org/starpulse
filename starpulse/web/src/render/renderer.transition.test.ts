// @vitest-environment jsdom
// A Board transition arrow and a tied DAG's hangar name are not links: hovering names them and clicking stays on the Board with no panel.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Dag, Snapshot } from "../api";
import { laidOut } from "../tests/sceneFixtures";
import type { Ties } from "./dagTies";
import { HudStore } from "./hud";
import type { Probe } from "./rendererTypes";
import { spelled } from "../tests/spelled";

const push = vi.hoisted(() => ({ snapshot: null as null | ((s: Snapshot) => void), ties: null as null | Ties }));

vi.mock("./dagTies", async (original) => {
  const real = await original<typeof import("./dagTies")>();
  return { ...real, boardTies: (...args: Parameters<typeof real.boardTies>) => (push.ties = real.boardTies(...args)) };
});

vi.mock("../api/pageStream", async (original) => ({
  ...(await original<typeof import("../api/pageStream")>()),
  openStream: (handlers: { snapshot: (s: Snapshot) => void }) => {
    push.snapshot = handlers.snapshot;
    return { close: vi.fn(), wantJobs: vi.fn(), wantRows: vi.fn(), view: vi.fn() };
  },
}));
vi.mock("./fonts", () => ({ loadFonts: () => Promise.resolve(), loadLateFonts: () => Promise.resolve() }));

const NOW = 1_700_000_000;
const machine = {
  states: ["ready", "review", "done"].map((id, i) => ({ id, name: id, initial: i === 0, final: id === "done" })),
  transitions: [
    { source: "ready", target: "review", event: "PR_OPENED" },
    { source: "review", target: "done", event: "MERGED" },
  ],
  writers: { MERGED: [{ actor: "ci/apply", trigger: "schedule" }] },
  dagActors: ["ci/apply"],
};
const apply: Dag = {
  id: "row",
  name: "ci/apply",
  status: "SUCCEEDED",
  runId: "",
  startedOn: "",
  finishedOn: "",
  schedule: [],
  rerun: null,
  startUrl: "",
  pool: "ci/main",
  steps: [],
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

describe("a click on what the Board only names", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    vi.setSystemTime(NOW * 1000);
    push.snapshot = null;
    localStorage.clear();
    document.body.innerHTML = `<canvas id="c"></canvas><div id="tip"></div><div id="panel"></div><nav id="crumb"></nav>`;
    vi.stubGlobal("devicePixelRatio", 1);
    vi.stubGlobal("innerWidth", 1000);
    vi.stubGlobal("innerHeight", 900);
    vi.stubGlobal("fetch", async () => ({ ok: true, json: async () => spelled({}) }));
  });
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
    document.body.innerHTML = "";
  });

  /** The Board drawn from `snap`, with a way to read it, hover a screen point and click one. */
  async function drawn() {
    const { renderer } = await import("./renderer");
    const cv = document.getElementById("c") as HTMLCanvasElement,
      tip = document.getElementById("tip")!,
      panel = document.getElementById("panel")!;
    stubContext(cv);
    const r = renderer(cv, new HudStore(), { tip, panel });
    r.start();
    await vi.advanceTimersByTimeAsync(0);
    push.snapshot!(snap);
    await vi.advanceTimersByTimeAsync(2000);
    const probe = () => (window as unknown as { flowProbe: () => Probe }).flowProbe();
    const pointer = (at: { x: number; y: number }) => ({
      clientX: at.x + cv.getBoundingClientRect().left,
      clientY: at.y,
      button: 0,
      bubbles: true,
    });
    const hover = async (at: { x: number; y: number }) => {
      cv.dispatchEvent(new MouseEvent("mousemove", pointer(at)));
      await vi.advanceTimersByTimeAsync(500);
      return tip.textContent;
    };
    const click = async (at: { x: number; y: number }) => {
      cv.dispatchEvent(new MouseEvent("mousedown", pointer(at)));
      cv.dispatchEvent(new MouseEvent("mouseup", pointer(at)));
      await vi.advanceTimersByTimeAsync(2000);
    };
    return { r, panel, probe, hover, click };
  }

  it("names a path's events on hover and opens nothing on a click, even with a DAG writing one of them", async () => {
    const { r, panel, probe, hover, click } = await drawn();
    const at = probe().edges!.find((e) => e.s === "review" && e.t === "done")!.pts[10];

    const card = await hover(at);
    expect(card).toContain("MERGED");
    expect(card).not.toContain("Ledger");
    await click(at);

    expect(probe().path).toBe("board");
    expect(panel.classList.contains("open")).toBe(false);
    r.stop();
  });

  it("names a hangar's DAGs and their status on hover, offers no click and stays on the Board when clicked", async () => {
    const { r, panel, probe, hover, click } = await drawn();
    const [hangar] = push.ties!.pivots,
      state = probe().states.find((s) => s.id === hangar.state)!,
      k = probe().fit;
    const name = {
      x: state.x + ((hangar.box[0] + hangar.box[2]) / 2 - hangar.c.x) * k,
      y: state.y + ((hangar.box[1] + hangar.box[3]) / 2 - hangar.c.y) * k,
    };

    const card = await hover(name);
    expect(card).toContain("DAGs that act on");
    expect(card).toContain("apply writes MERGED · succeeded");
    expect(card).not.toContain("click");
    await click(name);

    expect(probe().path).toBe("board");
    expect(panel.classList.contains("open")).toBe(false);
    r.stop();
  });
});
