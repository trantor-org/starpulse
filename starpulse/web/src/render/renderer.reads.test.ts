// @vitest-environment jsdom
// The Star Map's first read holds only what the Board draws: a level on a machine asks the stream for its rows when it opens, and a task asks
// for its whole trail when it is hovered or clicked, and its machine rows when it is clicked.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { RawTask, Snapshot } from "../api";
import { layoutOf } from "../tests/sceneFixtures";
import { HudStore } from "./hud";
import { BOARD } from "./levels";
import { spelled } from "../tests/spelled";
import { v1History } from "../tests/v1Answers";

const push = vi.hoisted(() => ({
  handlers: null as null | {
    snapshot: (s: Snapshot) => void;
    live: (on: boolean) => void;
    traceFailed?: (task: string) => void;
  },
  wantTrace: null as unknown as (t: string) => void,
  wantRows: null as unknown as (m: string[]) => void,
  wantSuns: null as unknown as (m: string) => void,
}));

vi.mock("../api/pageStream", async (original) => ({
  ...(await original<typeof import("../api/pageStream")>()),
  openStream: (handlers: { snapshot: (s: Snapshot) => void; live: (on: boolean) => void }) => {
    push.handlers = handlers;
    return {
      close: vi.fn(),
      wantJobs: vi.fn(),
      wantRows: push.wantRows,
      view: vi.fn(),
      wantProgress: vi.fn(),
      wantSuns: push.wantSuns,
      wantTrace: push.wantTrace,
    };
  },
}));
vi.mock("./fonts", () => ({
  loadFonts: () => Promise.resolve(),
  loadLateFonts: () => Promise.resolve(),
}));
const machine = (ids: string[]) => {
  const states = ids.map((id, i) => ({ id, name: id, initial: i === 0, final: false }));
  return { states, transitions: [] };
};
const task = (id: string, state: string): RawTask => ({ id, title: id, state, model: "standard", labels: [] });
const place = (id: string, x: number) => ({
  id,
  x,
  y: 320,
  r: 40,
  R: 90,
  lines: [
    { text: id, size: 13, y: -2, sub: false },
    { text: "1", size: 11, y: 13, sub: true },
  ],
});
/** A Board whose Review state opens the ci machine, with one task in Review. */
const SNAP = {
  graphs: ["board", "ci"],
  flows: [
    {
      name: "board",
      agents: [task("TASK-1", "review")],
      machine: { ...machine(["ready", "review"]), submachines: [{ state: "review", machine: "ci", when: "" }] },
    },
    { name: "ci", parent: null, agents: [], machine: machine(["opened", "passing"]) },
  ],
  roles: { ready: "ready", review: "review" },
  dags: [],
  domains: [],
  cues: [],
  settled: {},
  error: null,
  now: 1_700_000_000,
  layout: [
    {
      lines: 1,
      shape: 1400 / 900,
      width: 1000,
      height: 640,
      zoom: 1,
      states: [place("ready", 250), place("review", 750)],
      paths: [],
    },
  ],
} as unknown as Snapshot;

/** The colour stops of every gradient made since the last reset: a traced route's are drawn at 0.95. */
const stops: string[] = [];
/** Every fill style set since the last reset. */
const fills: unknown[] = [];
const routeStops = () => stops.filter((c) => c.endsWith("0.95)"));
function stubContext(cv: HTMLCanvasElement) {
  const store: Record<string, unknown> = {};
  const cx = new Proxy({} as Record<string, unknown>, {
    get: (_, p: string) => {
      if (p in store) return store[p];
      if (p === "canvas") return cv;
      if (p === "createRadialGradient" || p === "createLinearGradient")
        return () => ({ addColorStop: (_: number, c: string) => void stops.push(c) });
      if (p === "measureText") return (s: string) => ({ width: String(s).length * 6 });
      return () => {};
    },
    set: (_, p: string, v) => (p === "fillStyle" && fills.push(v), (store[p] = v), true),
  }) as unknown as CanvasRenderingContext2D;
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(cx);
}

describe("the Star Map's later reads", () => {
  const fetches: string[] = [];
  beforeEach(() => {
    vi.useFakeTimers();
    push.handlers = null;
    push.wantTrace = vi.fn();
    push.wantRows = vi.fn();
    push.wantSuns = vi.fn();
    fetches.length = 0;
    vi.stubGlobal("fetch", (url: string) => {
      fetches.push(String(url));
      const rows = [{ machine: "ci", state: "passing", steps: 2, active: 1 }];
      // a clicked task's own rows are its newest history entries
      const { history } = v1History([{ machine: "ci", id: "TASK-1", state: "passing", active: 1 }]);
      return Promise.resolve(Response.json(spelled({ position: 1, items: rows, history, nextPageToken: "" })));
    });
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
  });

  async function open(sky: Snapshot = SNAP, hud = new HudStore()) {
    const { renderer } = await import("./renderer");
    const cv = document.getElementById("c") as HTMLCanvasElement;
    stubContext(cv);
    const r = renderer(cv, hud, {
      tip: document.getElementById("tip")!,
      panel: document.getElementById("panel")!,
    });
    r.start();
    await vi.advanceTimersByTimeAsync(0);
    push.handlers!.snapshot(sky);
    await vi.advanceTimersByTimeAsync(200);
    return r;
  }

  it("asks for a machine's suns and whole rows when its level opens, and for none on the Board", async () => {
    const r = await open();
    expect(push.wantRows).not.toHaveBeenCalled();
    expect(push.wantSuns).not.toHaveBeenCalled();
    r.go([...BOARD, { kind: "state", id: "review" }]);
    await vi.advanceTimersByTimeAsync(200);
    expect(vi.mocked(push.wantRows).mock.calls).toEqual([[["ci"]]]);
    expect(vi.mocked(push.wantSuns).mock.calls).toEqual([["ci"]]);
    r.stop();
  });

  it("asks for a task's Board row alone when it is hovered on the Board", async () => {
    const r = await open();
    expect(push.wantTrace).not.toHaveBeenCalled();
    r.spot({ kind: "task", id: "TASK-1", lane: "review" });
    await vi.advanceTimersByTimeAsync(100);
    expect(vi.mocked(push.wantTrace).mock.calls).toEqual([["TASK-1", "board"]]);
    r.stop();
  });

  const BOARD_LANES = ["new", "ready", "in_progress", "needs_attention", "review", "done"];
  const flows = (agents: RawTask[]) => {
    const board = machine(BOARD_LANES);
    return [
      {
        name: "board",
        agents,
        machine: { ...board, states: board.states.map((s) => ({ ...s, final: s.id === "done" })) },
      },
    ];
  };
  /** A Board of six lanes holding `agents` and `settled`, with the lane path of each task in `lanePaths`. */
  const lanes = (over: object) =>
    ({
      ...SNAP,
      flows: flows([]),
      layout: [{ ...SNAP.layout![0], states: BOARD_LANES.map((id, i) => place(id, 100 + 160 * i)) }],
      ...over,
    }) as unknown as Snapshot;
  const step = (state: string, at: number) => ({ state, event: `to_${state}`, at });
  const hopsIn = (panel: HTMLElement) =>
    [...panel.querySelectorAll("#trace-slot table.trace tr")].map((row) => row.querySelectorAll("td")[2].textContent);

  /** Moves the pointer onto the dot of `id`, and waits for its trace read to be asked. */
  async function hoverDot(id: string) {
    const cv = document.getElementById("c") as HTMLCanvasElement,
      tip = document.getElementById("tip")!;
    const dot = (window as unknown as { flowProbe: () => { tasks: { id: string; x: number; y: number }[] } })
      .flowProbe()
      .tasks.find((t) => t.id === id)!;
    const pointer = { clientX: dot.x + cv.getBoundingClientRect().left, clientY: dot.y, bubbles: true };
    cv.dispatchEvent(new MouseEvent("mousemove", pointer));
    await vi.advanceTimersByTimeAsync(100);
    expect(push.wantTrace).toHaveBeenCalledWith(id, "board");
    return { cv, tip, pointer };
  }

  /** Hovers the dot of `id`, hands over `after` as the trace read's snapshot, and answers the tip's text before clicking the dot. */
  async function trace(before: Snapshot, after: Snapshot, id: string) {
    const r = await open(before);
    const { cv, tip, pointer } = await hoverDot(id);
    push.handlers!.snapshot(after);
    await vi.advanceTimersByTimeAsync(500);
    const card = tip.textContent;
    cv.dispatchEvent(new MouseEvent("mousedown", pointer));
    cv.dispatchEvent(new MouseEvent("mouseup", pointer));
    await vi.advanceTimersByTimeAsync(500);
    return { r, card, panel: document.getElementById("panel")! };
  }

  it("traces every lane change of a settled task's lane path once it is read", async () => {
    const at = Math.floor(Date.now() / 1000);
    const sky = lanes({ settled: { "TASK-9": { state: "done", at, created: at - 500, title: "Finished" } } });
    const path = ["ready", "in_progress", "needs_attention", "in_progress", "review", "done"].map((state, i) =>
      step(state, at - 500 + 100 * i),
    );
    const { r, card, panel } = await trace(sky, { ...sky, lanePaths: { "TASK-9": path } }, "TASK-9");

    expect(card).toContain("5 steps");
    expect(card).toContain("1 loop");
    expect(hopsIn(panel)).toEqual([
      "ready → in_progress",
      "in_progress → needs_attention",
      "needs_attention → in_progress",
      "in_progress → review",
      "review → done",
    ]);
    r.stop();
  });

  it("draws a task archived today in its model's colour, and opens it when its dot is clicked", async () => {
    const at = Math.floor(Date.now() / 1000),
      ids = ["ready", "archived"],
      board = machine(ids);
    const sky = lanes({
      flows: [
        {
          name: "board",
          agents: [],
          machine: { ...board, states: board.states.map((s) => ({ ...s, final: s.id === "archived" })) },
        },
      ],
      layout: [{ ...SNAP.layout![0], states: ids.map((id, i) => place(id, 250 + 500 * i)) }],
      settled: { "TASK-9": { state: "archived", at, created: at - 500, title: "Dropped", model: "deep" } },
    });
    fills.length = 0;
    const { r, panel } = await trace(sky, { ...sky, lanePaths: { "TASK-9": [step("archived", at)] } }, "TASK-9");
    const { rgba, tierColor } = await import("./draw");

    expect(tierColor("deep")).not.toBe(tierColor("standard"));
    expect(fills).toContain(rgba(tierColor("deep"), 0.8));
    expect([panel.classList.contains("open"), panel.querySelector("h2")!.textContent]).toEqual([
      true,
      "TASK-9 — Dropped",
    ]);
    r.stop();
  });

  /** A Board with declared paths, holding a settled TASK-9 whose lane path is unread and `agents`: a route needs a path to draw. */
  const unread = (agents: RawTask[] = []) => {
    const at = Math.floor(Date.now() / 1000);
    const board = flows(agents)[0];
    const transitions = [{ source: "review", target: "done", event: "done" }];
    const sky = lanes({
      flows: [{ ...board, machine: { ...board.machine, transitions } }],
      settled: { "TASK-9": { state: "done", at, created: at - 500, title: "Finished" } },
    });
    const path = [step("review", at - 500), step("done", at)];
    return {
      sky: { ...sky, layout: layoutOf(sky) },
      read: { ...sky, layout: layoutOf(sky), lanePaths: { "TASK-9": path } } as Snapshot,
    };
  };

  it("shows no route and no card for a settled task until its lane path is read, then both", async () => {
    const { sky, read } = unread();
    const r = await open(sky);
    stops.length = 0;
    const { tip } = await hoverDot("TASK-9");
    expect([routeStops(), tip.style.opacity]).toEqual([[], "0"]);

    push.handlers!.snapshot(read);
    await vi.advanceTimersByTimeAsync(500);
    expect(routeStops().length).toBeGreaterThan(0);
    expect(tip.style.opacity).toBe("1");
    expect(tip.textContent).toContain("1 step");
    expect(tip.textContent).toContain("8m start to end");
    r.stop();
  });

  it("hides the last task's card on an unread one, and shows nothing of a read that lands after the pointer left", async () => {
    const { sky, read } = unread([{ ...task("TASK-2", "review"), entered: 1_699_999_000 }]);
    const r = await open(sky);
    const { cv, tip } = await hoverDot("TASK-2");
    expect(tip.style.opacity).toBe("1");
    await hoverDot("TASK-9");
    expect(tip.style.opacity).toBe("0");

    cv.dispatchEvent(new MouseEvent("mousemove", { clientX: 2, clientY: 2, bubbles: true }));
    await vi.advanceTimersByTimeAsync(100);
    stops.length = 0;
    push.handlers!.snapshot(read);
    await vi.advanceTimersByTimeAsync(500);
    expect([routeStops(), tip.style.opacity]).toEqual([[], "0"]);
    r.stop();
  });

  it("shows the card as unavailable when the lane path read fails", async () => {
    const { sky } = unread();
    const r = await open(sky);
    const { cv, tip, pointer } = await hoverDot("TASK-9");

    push.handlers!.traceFailed!("TASK-9");
    await vi.advanceTimersByTimeAsync(500);
    expect(tip.style.opacity).toBe("1");
    expect(tip.textContent).toContain("history unavailable");

    // a click asks again, and the pinned panel's section stays empty until that read lands or fails
    const slot = () => document.querySelector("#trace-slot")!.textContent;
    cv.dispatchEvent(new MouseEvent("mousedown", pointer));
    cv.dispatchEvent(new MouseEvent("mouseup", pointer));
    await vi.advanceTimersByTimeAsync(500);
    expect(slot()).toBe("");
    push.handlers!.traceFailed!("TASK-9");
    expect(slot()).toBe("history unavailable");
    r.stop();
  });

  it("traces every lane change of an open card, and a move the card holds past the path it read", async () => {
    const card = (state: string, previous: string, entered: number) => ({
      ...task("TASK-2", state),
      previous,
      entered,
    });
    const path = ["ready", "in_progress", "needs_attention", "in_progress"].map((state, i) =>
      step(state, 1_699_999_000 + 100 * i),
    );
    const sky = lanes({ flows: flows([card("in_progress", "needs_attention", 1_699_999_300)]) });
    const { r, panel } = await trace(sky, { ...sky, lanePaths: { "TASK-2": path } }, "TASK-2");
    expect(hopsIn(panel)).toEqual([
      "ready → in_progress",
      "in_progress → needs_attention",
      "needs_attention → in_progress",
    ]);

    push.handlers!.snapshot({
      ...sky,
      flows: flows([card("review", "in_progress", 1_699_999_400)]),
      lanePaths: { "TASK-2": path },
    } as unknown as Snapshot);
    await vi.advanceTimersByTimeAsync(500);
    expect(hopsIn(panel).slice(3)).toEqual(["in_progress → review"]);

    // a dropped connection holds no lane path: the pinned task's is asked of the next one
    vi.mocked(push.wantTrace).mockClear();
    push.handlers!.live(false);
    push.handlers!.snapshot(sky);
    expect(push.wantTrace).toHaveBeenCalledWith("TASK-2", "board");
    r.stop();
  });

  it("holds a task's card and panel while no read has named it, then shows both", async () => {
    // the map's first draw holds no name; the reads behind it bring it
    const sky = (title: string) =>
      lanes({ flows: flows([{ ...task("TASK-2", "review"), title, entered: 1_699_999_000 }]) });
    const hud = new HudStore();
    // the navigator's card models, which the page loads after its first paint
    await (await import("./hudViews")).loadHudViews();
    const r = await open(sky(""), hud);
    const { cv, tip, pointer } = await hoverDot("TASK-2");
    const panel = document.getElementById("panel")!;
    cv.dispatchEvent(new MouseEvent("mousedown", pointer));
    cv.dispatchEvent(new MouseEvent("mouseup", pointer));
    await vi.advanceTimersByTimeAsync(500);
    expect([tip.style.opacity, panel.classList.contains("open"), panel.textContent]).toEqual(["0", false, ""]);

    push.handlers!.snapshot(sky("Draw the map"));
    await vi.advanceTimersByTimeAsync(500);
    expect([tip.style.opacity, panel.classList.contains("open")]).toEqual(["1", true]);
    expect(tip.textContent).toContain("Draw the map");
    expect(panel.querySelector("h2")!.textContent).toBe("TASK-2 — Draw the map");
    // the navigator lists the task by the same name
    expect(hud.get().cards.map((c) => c.title)).toEqual(["Draw the map"]);
    r.stop();
  });

  it("holds a machine level's panel until its task is named, its hover card reading the same before and after", async () => {
    // the first draw's task row has no title; the list read's titles it by its key, under the card's name
    const sky = (name: string, rowTitle: string) =>
      lanes({
        suns: { ci: [{ ...SNAP.layout![0], states: [place("opened", 250), place("passing", 750)] }] },
        flows: [
          {
            ...flows([{ ...task("TASK-2", "review"), title: name }])[0],
            machine: { ...SNAP.flows[0]!.machine, ...flows([])[0].machine },
          },
          {
            ...SNAP.flows[1],
            agents: [{ ...task("TASK-2", "passing"), task: "TASK-2", title: rowTitle, steps: 2, active: 1 }],
          },
        ],
      });
    const r = await open(sky("", ""));
    r.go([...BOARD, { kind: "state", id: "review" }, { kind: "machine", flow: "ci" }]);
    await vi.advanceTimersByTimeAsync(2_000);
    const cv = document.getElementById("c") as HTMLCanvasElement,
      tip = document.getElementById("tip")!,
      panel = document.getElementById("panel")!;
    const dot = (window as unknown as { flowProbe: () => { tasks: { id: string; x: number; y: number }[] } })
      .flowProbe()
      .tasks.find((t) => t.id === "TASK-2")!;
    const pointer = { clientX: dot.x + cv.getBoundingClientRect().left, clientY: dot.y, bubbles: true };
    cv.dispatchEvent(new MouseEvent("mousemove", pointer));
    await vi.advanceTimersByTimeAsync(100);
    const card = tip.textContent;
    expect([tip.style.opacity, card]).toEqual(["1", expect.stringContaining("TASK-2")]);
    cv.dispatchEvent(new MouseEvent("mousedown", pointer));
    cv.dispatchEvent(new MouseEvent("mouseup", pointer));
    await vi.advanceTimersByTimeAsync(100);
    expect([panel.classList.contains("open"), panel.textContent]).toEqual([false, ""]);

    push.handlers!.snapshot(sky("Draw the map", "TASK-2"));
    await vi.advanceTimersByTimeAsync(500);
    expect(panel.querySelector("h2")!.textContent).toBe("TASK-2 — Draw the map");
    cv.dispatchEvent(new MouseEvent("mousemove", pointer));
    await vi.advanceTimersByTimeAsync(100);
    expect(tip.textContent).toBe(card);
    r.stop();
  });

  it.each([
    ["Escape", () => void dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" }))],
    ["a level change", (r: Awaited<ReturnType<typeof open>>) => r.go([{ kind: "board" }])],
  ])("drops a click on a task no read has named after %s", async (_, leave) => {
    const sky = (title: string) =>
      lanes({ flows: flows([{ ...task("TASK-2", "review"), title, entered: 1_699_999_000 }]) });
    const r = await open(sky(""));
    const { cv, pointer } = await hoverDot("TASK-2");
    cv.dispatchEvent(new MouseEvent("mousedown", pointer));
    cv.dispatchEvent(new MouseEvent("mouseup", pointer));

    leave(r);
    await vi.advanceTimersByTimeAsync(500);
    push.handlers!.snapshot(sky("Draw the map"));
    await vi.advanceTimersByTimeAsync(500);

    expect(document.getElementById("panel")!.classList.contains("open")).toBe(false);
    r.stop();
  });

  it("lists a clicked task's machines from their rows, read without trails", async () => {
    const r = await open();
    r.selectTask("TASK-1");
    await vi.advanceTimersByTimeAsync(100);
    expect(push.wantTrace).toHaveBeenCalledWith("TASK-1", "board");
    expect(fetches.filter((u) => u.includes("TASK-1"))).toEqual([
      "/api/v1/machines/-/history?pageSize=500&filter=taskId%3DTASK-1%20AND%20latest%3Dtrue",
    ]);
    expect(document.getElementById("panel")!.textContent).toContain("ci · passing");
    r.stop();
  });

  it("says the machines are being read until the rows land, and that they could not be read when it fails", async () => {
    let answer: (r: Response) => void = () => {};
    vi.stubGlobal("fetch", () => new Promise<Response>((go) => (answer = go)));
    const r = await open();
    r.selectTask("TASK-1");
    await vi.advanceTimersByTimeAsync(0);
    const cell = () => document.querySelector("#panel .machines")!.textContent;
    expect(cell()).toBe("reading…");
    answer(new Response("{}", { status: 500 }));
    await vi.advanceTimersByTimeAsync(100);
    expect(cell()).toBe("could not be read");
    r.stop();
  });

  /** The Board's task in Review is also in the ci machine its state opens, whose suns the Review level draws. */
  const ciSnap = {
    ...SNAP,
    suns: { ci: [{ ...SNAP.layout![0], states: [place("opened", 250), place("passing", 750)] }] },
    flows: [
      SNAP.flows[0],
      {
        ...SNAP.flows[1],
        agents: [
          {
            ...task("TASK-1", "passing"),
            task: "TASK-1",
            active: 1_699_999_900,
            steps: 1,
            trail: [{ state: "passing", event: "PASS", at: 1_699_999_900 }],
          },
        ],
      },
    ],
  } as unknown as Snapshot;

  it("asks for the level's machine row alone on a task hovered on the Board first", async () => {
    const r = await open(ciSnap);
    r.spot({ kind: "task", id: "TASK-1", lane: "review" });
    await vi.advanceTimersByTimeAsync(100);
    r.spot(null);
    r.go([...BOARD, { kind: "state", id: "review" }]);
    await vi.advanceTimersByTimeAsync(2500);
    vi.mocked(push.wantTrace).mockClear();
    const dot = (window as unknown as { flowProbe: () => { targets: { name: string; x: number; y: number }[] } })
      .flowProbe()
      .targets.find((t) => t.name === "TASK-1")!;
    const cv = document.getElementById("c") as HTMLCanvasElement;
    cv.dispatchEvent(
      new MouseEvent("mousemove", { clientX: dot.x + cv.getBoundingClientRect().left, clientY: dot.y, bubbles: true }),
    );
    await vi.advanceTimersByTimeAsync(100);
    expect(vi.mocked(push.wantTrace).mock.calls).toEqual([["TASK-1", "ci"]]);
    expect(document.getElementById("tip")!.textContent).toContain("1 step");
    r.stop();
  });

  it("shows only the newest event of a task on a machine that keeps no history, on its card and its panel", async () => {
    const [board, ci] = ciSnap.flows;
    const session = (trail?: { state: string; event: string; at: number }[]) =>
      ({
        ...ciSnap,
        graphs: ["board", "harness"],
        suns: { harness: ciSnap.suns!.ci },
        flows: [
          {
            ...board,
            machine: { ...board!.machine, submachines: [{ state: "review", machine: "harness", when: "" }] },
          },
          {
            ...ci,
            name: "harness",
            machine: { ...ci!.machine, stateOnly: true },
            agents: [{ ...ci!.agents[0], steps: trail?.length, trail }],
          },
        ],
      }) as unknown as Snapshot;
    const r = await open(session());
    r.go([...BOARD, { kind: "state", id: "review" }]);
    await vi.advanceTimersByTimeAsync(2500);
    const cv = document.getElementById("c") as HTMLCanvasElement;
    const point = () => {
      const dot = (window as unknown as { flowProbe: () => { targets: { name: string; x: number; y: number }[] } })
        .flowProbe()
        .targets.find((t) => t.name === "TASK-1")!;
      return { clientX: dot.x + cv.getBoundingClientRect().left, clientY: dot.y, bubbles: true };
    };
    const tip = () => document.getElementById("tip")!.textContent;
    cv.dispatchEvent(new MouseEvent("mousemove", point()));
    await vi.advanceTimersByTimeAsync(100);
    expect(tip()).toContain("reading…");

    push.handlers!.snapshot(
      session([
        { state: "opened", event: "SESSION_STARTED", at: 1_699_999_800 },
        { state: "passing", event: "SESSION_STOPPED", at: 1_699_999_900 },
      ]),
    );
    await vi.advanceTimersByTimeAsync(200);
    cv.dispatchEvent(new MouseEvent("mousemove", point()));
    await vi.advanceTimersByTimeAsync(100);
    expect(tip()).toContain("SESSION_STOPPED → passing");
    expect(tip()).not.toMatch(/SESSION_STARTED|step|loop|so far|since|forecast|path/);

    cv.dispatchEvent(new MouseEvent("mousedown", point()));
    cv.dispatchEvent(new MouseEvent("mouseup", point()));
    await vi.advanceTimersByTimeAsync(200);
    const panel = document.getElementById("panel")!;
    expect([...panel.querySelectorAll(".steps tr td:last-child")].map((td) => td.textContent)).toEqual([
      "SESSION_STOPPED → passing",
    ]);
    expect(panel.querySelector("#trace-slot")!.textContent).toBe("");
    r.stop();
  });

  it("reads the path of a hovered and a pinned machine task again on a new connection, and none with neither", async () => {
    const r = await open(ciSnap);
    r.go([...BOARD, { kind: "state", id: "review" }]);
    await vi.advanceTimersByTimeAsync(2500);
    const reconnected = async () => {
      vi.mocked(push.wantTrace).mockClear();
      push.handlers!.live(false);
      push.handlers!.live(true);
      push.handlers!.snapshot(ciSnap);
      await vi.advanceTimersByTimeAsync(200);
      return vi.mocked(push.wantTrace).mock.calls;
    };
    expect(await reconnected()).toEqual([]);
    const dot = (window as unknown as { flowProbe: () => { targets: { name: string; x: number; y: number }[] } })
      .flowProbe()
      .targets.find((t) => t.name === "TASK-1")!;
    const cv = document.getElementById("c") as HTMLCanvasElement;
    const pointer = { clientX: dot.x + cv.getBoundingClientRect().left, clientY: dot.y, bubbles: true };
    cv.dispatchEvent(new MouseEvent("mousemove", pointer));
    await vi.advanceTimersByTimeAsync(100);
    expect(await reconnected()).toEqual([["TASK-1", "ci"]]);

    cv.dispatchEvent(new MouseEvent("mousedown", pointer));
    cv.dispatchEvent(new MouseEvent("mouseup", pointer));
    cv.dispatchEvent(new MouseEvent("mouseleave"));
    expect(await reconnected()).toEqual([["TASK-1", "ci"]]); // the pointer is off the map: the pin alone asks
    r.stop();
  });

  it("lists a clicked machine task's steps, and is not drawn again by a later snapshot once the map has moved to another level", async () => {
    const r = await open(ciSnap);
    const cv = document.getElementById("c") as HTMLCanvasElement,
      panel = document.getElementById("panel")!;
    r.go([...BOARD, { kind: "state", id: "review" }]);
    await vi.advanceTimersByTimeAsync(2500);
    const probe = () =>
      (window as unknown as { flowProbe: () => { targets: { name: string; x: number; y: number }[] } }).flowProbe();
    const dot = probe().targets.find((t) => t.name === "TASK-1")!;
    const pointer = { clientX: dot.x + cv.getBoundingClientRect().left, clientY: dot.y, bubbles: true };
    cv.dispatchEvent(new MouseEvent("mousemove", pointer));
    await vi.advanceTimersByTimeAsync(100);
    cv.dispatchEvent(new MouseEvent("mousedown", pointer));
    cv.dispatchEvent(new MouseEvent("mouseup", pointer));
    expect(panel.classList.contains("open")).toBe(true);
    expect(panel.querySelector(".steps")!.textContent).toContain("PASS → passing");

    r.go(BOARD);
    push.handlers!.snapshot(ciSnap);
    await vi.advanceTimersByTimeAsync(200);
    expect(panel.classList.contains("open")).toBe(false);
    r.stop();
  });
});
