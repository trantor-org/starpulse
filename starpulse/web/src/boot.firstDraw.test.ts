// @vitest-environment jsdom
// The page's first draw of the Star Map: nothing is asked or started ahead of it that the map does not need.
// @ts-expect-error Vitest runs this test in Node; production source stays browser-only.
import { readFileSync } from "node:fs";
// @ts-expect-error Same Node-only import: jsdom swaps the global URL for one readFileSync refuses.
import { URL as NodeURL } from "node:url";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { BOARD_DRAWN } from "./shared/boardMark";
import { spelled } from "./tests/spelled";

vi.mock("./render/fonts", () => ({ loadFonts: () => Promise.resolve(), loadLateFonts: () => Promise.resolve() }));

const page = readFileSync(new NodeURL("../index.html", import.meta.url), "utf8");
const frames = page.slice(page.indexOf("<body>") + 6, page.indexOf('<script type="module"'));

const place = (id: string, x: number) => ({
  id,
  x,
  y: 320,
  r: 40,
  R: 90,
  lines: [{ text: id, size: 13, y: -2, sub: false }],
});
const MACHINE = {
  name: "board",
  states: [{ id: "ready", label: "Ready", initial: true, final: false }],
  transitions: [],
  children: [],
  parents: [],
};
const DRAWING = {
  levels: [{ lines: 1, shape: 1.5, width: 1000, height: 640, zoom: 1, states: [place("ready", 500)], paths: [] }],
  review: null,
};
const TASK = { id: "0190-1", key: "TASK-1", state: "ready", labels: [], dependencies: [], rel: { pullRequests: [] } };

/** The reads of the map's first picture, by path. */
const FIRST: Record<string, object> = {
  "/api/v1/tasks": { position: 1, tasks: [TASK], nextPageToken: "" },
  "/api/v1/machines/-/history": { position: 1, history: [], nextPageToken: "" },
  "/api/v1/machines": { machines: [MACHINE], nextPageToken: "" },
  "/api/v1/machines/board/drawing": DRAWING,
  "/api/v1/board": { taskPrefix: "TASK", roles: { ready: "ready" }, phaseMachine: null },
};
const PICTURE = Object.keys(FIRST);
/** Answers the first picture's reads and no other: those behind it, the finished tasks' lists among them, wait for ever
 *  unless `finished` answers those lists. */
const picture = (url: string, finished = false) => {
  const [path, query = ""] = url.split("?");
  const body = FIRST[path!];
  return body && (finished || !/completedOn|archivedOn/.test(query))
    ? Promise.resolve(Response.json(spelled(body)))
    : new Promise<Response>(() => {});
};

let rafs: Map<number, FrameRequestCallback>, asks: number;
const frame = () => {
  const due = [...rafs.values()];
  rafs.clear();
  due.forEach((f) => f(performance.now()));
};
const settle = () => new Promise((resolve) => setTimeout(resolve, 0));
const marked = () => performance.getEntriesByName(BOARD_DRAWN).length > 0;
/** Each URL asked, with whether the first map had been drawn by then. */
let sent: [url: string, drawn: boolean][];
let draws: number;

beforeEach(() => {
  vi.resetModules();
  [rafs, asks, sent, draws] = [new Map(), 0, [], 0];
  vi.stubGlobal("requestAnimationFrame", (cb: FrameRequestCallback) => (rafs.set(++asks, cb), asks));
  vi.stubGlobal("cancelAnimationFrame", (id: number) => rafs.delete(id));
  // the server fills the page with the display choices, so the first draw waits on the map's reads alone
  vi.stubGlobal("__boot", { prefs: { opensOn: "star-map" } });
  vi.stubGlobal("fetch", (url: string) => {
    sent.push([url, marked()]);
    return picture(url);
  });
  const context = (map: boolean) =>
    new Proxy({} as Record<string, unknown>, {
      get: (held, name: string) => {
        if (name in held) return held[name];
        if (name === "measureText") return (s: string) => ({ width: s.length * 6 });
        if (name === "createRadialGradient" || name === "createLinearGradient")
          return () => ({ addColorStop: () => {} });
        // every draw of the map clears its canvas once
        return () => void (map && name === "clearRect" && draws++);
      },
    }) as unknown as CanvasRenderingContext2D;
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockImplementation(function (this: HTMLCanvasElement) {
    return context(this.id === "c");
  } as unknown as typeof HTMLCanvasElement.prototype.getContext);
  performance.clearMarks(BOARD_DRAWN);
  localStorage.clear();
  history.replaceState(null, "", "/?view=star-map");
  document.body.innerHTML = frames;
});
afterEach(async () => {
  (await import("./boot")).booted()!.renderer!.stop();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  document.body.innerHTML = "";
});

describe("the page's first draw of the Star Map", () => {
  const asked = (path: string) => sent.filter(([url]) => url === path).map(([, drawn]) => drawn);

  it("asks only for the map's first picture before drawing it, then sends the other reads, settings and health", async () => {
    vi.stubGlobal("fetch", (url: string) => {
      sent.push([url, marked()]);
      return picture(url, true);
    });
    const { boot } = await import("./boot");
    boot(vi.fn());

    await vi.waitFor(() => expect(marked()).toBe(true));
    frame();
    frame();

    const early = sent.filter(([, drawn]) => !drawn).map(([url]) => url.split("?")[0]);
    expect(early.toSorted()).toEqual(PICTURE.toSorted());
    await vi.waitFor(() => expect(asked("/api/v1/admin")).toEqual([true]));
    expect(asked("/api/v1/health")).toEqual([true]);
  });

  it("asks the server's health on the retry of a map read that failed, with no map drawn", async () => {
    vi.stubGlobal("fetch", (url: string) => {
      sent.push([url, marked()]);
      return url.startsWith("/api/v1/board") ? Promise.resolve(new Response("{}", { status: 503 })) : picture(url);
    });
    const { boot } = await import("./boot");
    boot(vi.fn());

    await vi.waitFor(() => expect(asked("/api/v1/health")).toEqual([false]), { timeout: 5_000 });
  });

  it("paints nothing on the canvas, the background stars included, while the map's read is unanswered", async () => {
    vi.stubGlobal("fetch", () => new Promise<Response>(() => {}));
    const { boot } = await import("./boot");
    boot(vi.fn());

    await settle();
    expect(rafs.size).toBeGreaterThan(0);
    frame();
    frame();

    expect(draws).toBe(0);
  });

  it("draws the map as its data arrives, with no frame run, and draws again and mounts the page only once it is shown", async () => {
    const mount = vi.fn();
    const { boot } = await import("./boot");
    boot(mount);

    await vi.waitFor(() => expect(marked()).toBe(true));
    await settle();
    expect(draws).toBe(1);

    // the frame that shows the first draw
    frame();
    expect([draws, mount.mock.calls.length]).toEqual([1, 0]);

    frame();
    expect([draws, mount.mock.calls.length]).toEqual([2, 1]);
  });
});
