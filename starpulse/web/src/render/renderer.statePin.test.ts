// @vitest-environment jsdom
// A state with no lifecycle machine opens as a small sun: a task pinned there is traced by the lane change its sky holds, along the paths the level draws.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Snapshot } from "../api";
import { laidOut } from "../tests/sceneFixtures";
import { HudStore } from "./hud";
import { spelled } from "../tests/spelled";

const push = vi.hoisted(() => ({
  snapshot: null as null | ((s: Snapshot) => void),
  traced: [] as unknown[][],
}));

vi.mock("../api/pageStream", async (original) => ({
  ...(await original<typeof import("../api/pageStream")>()),
  openStream: (handlers: { snapshot: (s: Snapshot) => void }) => {
    push.snapshot = handlers.snapshot;
    return {
      close: vi.fn(),
      wantJobs: vi.fn(),
      wantRows: vi.fn(),
      wantSuns: vi.fn(),
      view: vi.fn(),
      wantTrace: (...asked: unknown[]) => void push.traced.push(asked),
    };
  },
}));
vi.mock("./fonts", () => ({ loadFonts: () => Promise.resolve(), loadLateFonts: () => Promise.resolve() }));

const NOW = 1_700_000_000;
const STATES = ["ready", "in_progress", "review", "done"];
// review both enters Done and takes a reopened task back, as the real Board's neighbours do
const machine = {
  states: STATES.map((id, i) => ({ id, name: id, initial: i === 0, final: id === "done" })),
  transitions: [
    "ready>in_progress",
    "in_progress>review",
    "review>in_progress",
    "review>done",
    "in_progress>done",
    "done>review",
  ]
    .map((t) => t.split(">"))
    .map(([source, target]) => ({ source, target, event: `${source}_${target}` })),
};
const snap = laidOut({
  graphs: ["board"],
  flows: [{ name: "board", agents: [], machine }],
  steps: ["drafting"],
  dags: [],
  domains: [],
  cues: [],
  settled: {
    "TASK-9": { state: "done", at: NOW - 60, created: null, title: "Finished", model: "@agent-standard-high" },
  },
  error: null,
  now: NOW,
});
/** Canvas 2D that accepts every call the frames make and keeps, since the last reset, where on screen each string was written and the ends of each
 *  gradient line. `picture` is the strings a canvas holds: a clear empties it, and pasting a saved picture adds that picture's strings. */
function stubContext(cv: HTMLCanvasElement) {
  const written: { s: string; x: number }[] = [],
    lines: number[][] = [],
    pictures = new WeakMap<HTMLCanvasElement, string[]>(),
    store: Record<string, unknown> = {};
  let [scale, left] = [1, 0];
  const contextOf = (own: HTMLCanvasElement) => {
    const shown: string[] = [];
    pictures.set(own, shown);
    return new Proxy({} as Record<string, unknown>, {
      get: (_, p: string) => {
        if (p in store) return store[p];
        if (p === "canvas") return cv;
        // the trace saves the transform, draws its veil and puts it back
        if (p === "setTransform")
          return (a: number | DOMMatrix, _b: number, _c: number, _d: number, e: number) =>
            void ([scale, left] = typeof a === "number" ? [a, e] : [a.a, a.e]);
        if (p === "fillText")
          return (s: string, x: number) => (shown.push(String(s)), written.push({ s: String(s), x: scale * x + left }));
        if (p === "clearRect") return () => void (shown.length = 0);
        if (p === "drawImage") return (from: HTMLCanvasElement) => void shown.push(...(pictures.get(from) ?? []));
        if (p === "createLinearGradient")
          return (x0: number, _y0: number, x1: number) => (lines.push([x0, x1]), { addColorStop() {} });
        if (p === "createRadialGradient") return () => ({ addColorStop() {} });
        if (p === "measureText") return (s: string) => ({ width: String(s).length * 6 });
        if (p === "getTransform") return () => ({ a: scale, e: left });
        return () => {};
      },
      set: (_, p: string, v) => ((store[p] = v), true),
    }) as unknown as CanvasRenderingContext2D;
  };
  const contexts = new WeakMap<HTMLCanvasElement, CanvasRenderingContext2D>();
  // every canvas, the ones a level transition snapshots into too
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockImplementation(function (this: HTMLCanvasElement) {
    if (!contexts.has(this)) contexts.set(this, contextOf(this));
    return contexts.get(this)!;
  } as never);
  return { written, lines, picture: () => pictures.get(cv)! };
}

describe("the panel of a session run with no task", () => {
  const SESSION_ID = "3f2b1c9a-0d4e-4a7b-9c1e-5b6a7d8e9f01";
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
    document.body.innerHTML = "";
  });

  it("is headed by its machine's name, from a row that sends no title", async () => {
    vi.useFakeTimers();
    vi.setSystemTime(NOW * 1000);
    document.body.innerHTML = `<canvas id="c"></canvas><div id="tip"></div><div id="panel"></div><nav id="crumb"></nav>`;
    vi.stubGlobal("devicePixelRatio", 1);
    vi.stubGlobal("innerWidth", 1000);
    vi.stubGlobal("innerHeight", 900);
    const row = { machine: "harness", key: SESSION_ID, taskId: null, state: "running", steps: 0, activeOn: NOW - 90 };
    const { wholeRows } = await import("../api/starReads");
    const agents = await wholeRows(async <T>() => ({ position: 1, rows: [row], nextPageToken: "" }) as T, ["harness"]);
    const layout = {
      lines: 1,
      shape: 1000 / 900,
      width: 1000,
      height: 640,
      zoom: 1,
      states: [{ id: "running", x: 500, y: 320, r: 40, R: 90, lines: [] }],
      paths: [],
    };
    const harness = { states: [{ id: "running", name: "running", initial: true, final: false }], transitions: [] };
    const sky = {
      ...snap,
      graphs: ["board", "harness"],
      flows: [...snap.flows, { name: "harness", parent: null, agents, machine: harness }],
      suns: { harness: [layout] },
    } as unknown as Snapshot;
    const { renderer } = await import("./renderer");
    const { BOARD } = await import("./levels");
    const cv = document.getElementById("c") as HTMLCanvasElement,
      panel = document.getElementById("panel")!;
    stubContext(cv);
    const r = renderer(cv, new HudStore(), { tip: document.getElementById("tip")!, panel });
    r.start();
    await vi.advanceTimersByTimeAsync(0);
    push.snapshot!(sky);
    await vi.advanceTimersByTimeAsync(2000);
    r.go([...BOARD, { kind: "machine", flow: "harness" }]);
    await vi.advanceTimersByTimeAsync(2500);

    const dot = (window as unknown as { flowProbe: () => { targets: { name: string; x: number; y: number }[] } })
      .flowProbe()
      .targets.find((t) => t.name === SESSION_ID)!;
    const pointer = { clientX: dot.x + cv.getBoundingClientRect().left, clientY: dot.y, bubbles: true };
    for (const type of ["mousemove", "mousedown", "mouseup"]) {
      cv.dispatchEvent(new MouseEvent(type, pointer));
      await vi.advanceTimersByTimeAsync(100);
    }

    expect(panel.querySelector("h2")!.textContent).toBe(`${SESSION_ID} — harness`);
    r.stop();
  });
});

describe("a task pinned inside a state with no lifecycle machine", () => {
  const asked: { url: string; body: string }[] = [];
  beforeEach(() => {
    vi.useFakeTimers();
    vi.setSystemTime(NOW * 1000);
    asked.length = 0;
    push.snapshot = null;
    push.traced = [];
    document.body.innerHTML = `<canvas id="c"></canvas><div id="tip"></div><div id="panel"></div><nav id="crumb"></nav>`;
    vi.stubGlobal("devicePixelRatio", 1);
    vi.stubGlobal("innerWidth", 1000);
    vi.stubGlobal("innerHeight", 900);
    vi.stubGlobal("fetch", async (url: string, init: RequestInit) => {
      asked.push({ url, body: String(init?.body) });
      if (!url.startsWith("/api/v1/machines/-/rows?")) throw new Error("the page reads no history");
      // a machine the task never ran on answers a row of no steps
      const row = { key: "TASK-9", taskId: "0190-uuid", activeOn: NOW - 90 };
      const rows = [
        { ...row, machine: "build", state: "merged", steps: 3 },
        { ...row, machine: "qa", state: "queued", steps: 0 },
        { ...row, machine: "drafting", state: "start", steps: 2 }, // a step machine, which the page draws nowhere
      ];
      return Response.json(spelled({ position: 1, rows, nextPageToken: "" }));
    });
  });
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
    document.body.innerHTML = "";
  });

  it("lists nothing until its lane path is read, then lists it and lights the hop into the state, reading no other machine's trail", async () => {
    const READ = "/api/v1/machines/-/rows?pageSize=250&filter=taskId%3DTASK-9";
    const { renderer } = await import("./renderer");
    const cv = document.getElementById("c") as HTMLCanvasElement,
      panel = document.getElementById("panel")!;
    const { written, lines } = stubContext(cv);
    const r = renderer(cv, new HudStore(), { tip: document.getElementById("tip")!, panel });
    r.start();
    await vi.advanceTimersByTimeAsync(0);
    push.snapshot!(snap);
    await vi.advanceTimersByTimeAsync(2000);
    r.go([{ kind: "board" }, { kind: "state", id: "done" }]);
    await vi.advanceTimersByTimeAsync(2000);

    written.length = lines.length = 0;
    r.selectTask("TASK-9");
    await vi.advanceTimersByTimeAsync(2000);
    expect(panel.querySelector("#trace-slot")!.textContent).toBe("");

    const lanePaths = {
      "TASK-9": [
        { state: "review", event: "to_review", at: NOW - 600 },
        { state: "done", event: "review_done", at: NOW - 60 },
      ],
    };
    push.snapshot!({ ...snap, lanePaths } as unknown as Snapshot);
    await vi.advanceTimersByTimeAsync(2000);

    expect(asked.map((a) => a.url)).toEqual([READ]);
    expect(push.traced).toEqual([["TASK-9", "board"]]);
    expect(panel.querySelector(".machines")!.textContent).toBe("build · merged");
    expect(panel.textContent).not.toContain("history unavailable");
    expect(panel.querySelector("#trace-slot")!.textContent).toContain("done");
    expect(lines.length).toBeGreaterThan(0);

    // a move posted while it is open reaches the pin through the sky, with no read
    const reopened = {
      id: "TASK-9",
      title: "Finished",
      state: "review",
      previous: "done",
      entered: NOW + 30,
      model: "@agent-standard-high",
    };
    push.snapshot!({
      ...snap,
      settled: {},
      lanePaths,
      now: NOW + 60,
      flows: [{ ...snap.flows[0], agents: [reopened] }],
    } as unknown as Snapshot);
    await vi.advanceTimersByTimeAsync(2000);

    expect(panel.querySelector("#trace-slot")!.textContent).toContain("review");
    expect(asked.map((a) => a.url)).toEqual([READ]);
    r.stop();
  });
});

describe("a task's path open on the Board", () => {
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
    document.body.innerHTML = "";
  });

  it("writes each lane's name once", async () => {
    vi.useFakeTimers();
    vi.setSystemTime(NOW * 1000);
    document.body.innerHTML = `<canvas id="c"></canvas><div id="tip"></div><div id="panel"></div><nav id="crumb"></nav>`;
    vi.stubGlobal("devicePixelRatio", 1);
    vi.stubGlobal("innerWidth", 1000);
    vi.stubGlobal("innerHeight", 900);
    vi.stubGlobal("fetch", async () => Response.json(spelled({ position: 1, rows: [], nextPageToken: "" })));
    const { renderer } = await import("./renderer");
    const cv = document.getElementById("c") as HTMLCanvasElement;
    const { picture } = stubContext(cv);
    const r = renderer(cv, new HudStore(), {
      tip: document.getElementById("tip")!,
      panel: document.getElementById("panel")!,
    });
    r.start();
    await vi.advanceTimersByTimeAsync(0);
    push.snapshot!(snap);
    await vi.advanceTimersByTimeAsync(2000);

    r.selectTask("TASK-9");
    const path = [
      { state: "review", event: "to_review", at: NOW - 600 },
      { state: "done", event: "review_done", at: NOW - 60 },
    ];
    push.snapshot!({ ...snap, lanePaths: { "TASK-9": path } } as unknown as Snapshot);
    await vi.advanceTimersByTimeAsync(3000);

    expect(STATES.map((name) => picture().filter((s) => s === name).length)).toEqual([1, 1, 1, 1]);
    r.stop();
  });
});
