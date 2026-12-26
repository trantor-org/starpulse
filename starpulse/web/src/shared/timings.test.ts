// @vitest-environment jsdom
// The page sends to the collector its configuration names, and sends nothing when none is named.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

let posts: ReturnType<typeof vi.fn>;
/** Every measurement posted so far, as the collector reads them. */
const posted = () =>
  posts.mock.calls.flatMap(([url, init]) =>
    url === "/faro" ? (JSON.parse(init.body as string).measurements ?? []) : [],
  );

beforeEach(() => {
  vi.resetModules();
  performance.clearMarks();
  // jsdom's performance has no timeline reads, which web-vitals makes
  Object.assign(Performance.prototype, { getEntriesByType: () => [] });
  posts = vi.fn(async () => new Response(null, { status: 202 }));
  vi.stubGlobal("fetch", posts);
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("the page's timings", () => {
  it("drop a timing the page was hidden during, which counts time nobody waited", async () => {
    vi.stubGlobal("__boot", { faroUrl: "/faro" });
    const frames: FrameRequestCallback[] = [];
    vi.stubGlobal("requestAnimationFrame", (f: FrameRequestCallback) => frames.push(f));
    const { sendThrough, timeToPaint } = await import("./timings");
    const sent: string[] = [];
    sendThrough((name) => sent.push(name));
    const paint = () => {
      while (frames.length) frames.shift()!(0);
    };

    timeToPaint("task_modal");
    Object.defineProperty(document, "visibilityState", { get: () => "hidden", configurable: true });
    document.dispatchEvent(new Event("visibilitychange"));
    delete (document as { visibilityState?: string }).visibilityState;
    paint();
    timeToPaint("view_switch");
    paint();

    expect(sent).toEqual(["view_switch"]);
  });

  it("leave board_drawn out on a page hidden when its Board draws", async () => {
    vi.stubGlobal("__boot", { faroUrl: "/faro" });
    vi.doMock("./faro", () => ({ startFaro: () => undefined }));
    Object.defineProperty(document, "visibilityState", { get: () => "hidden", configurable: true });
    const { markDrawn } = await import("./boardMark");
    const { sendThrough } = await import("./timings");
    const sent: string[] = [];
    sendThrough((name) => sent.push(name));

    markDrawn(true);

    expect(sent).toEqual([]);
    await vi.dynamicImportSettled(); // the SDK's import, while it is still the stub
    delete (document as { visibilityState?: string }).visibilityState;
    vi.doUnmock("./faro");
  });

  it.each([
    ["got no frames", () => 0, 0],
    ["was getting frames", (f: FrameRequestCallback) => (setTimeout(() => f(0), 16), 0), 1],
  ])("say on a board draw, and on the level it opened, that the page %s", async (_name, raf, framed) => {
    vi.useFakeTimers();
    vi.stubGlobal("__boot", { faroUrl: "/faro" });
    vi.stubGlobal("requestAnimationFrame", raf);
    vi.doMock("./faro", () => ({ startFaro: () => undefined }));
    const { markDrawn } = await import("./boardMark");
    const { sendThrough } = await import("./timings");
    const sent: unknown[] = [];
    sendThrough((name, _ms, also) => sent.push([name, also]));
    await vi.advanceTimersByTimeAsync(5000);

    markDrawn(true);

    expect(sent).toEqual([
      ["board_drawn", { board_framed: framed }],
      ["level_paint", { board_framed: framed }],
    ]);
    await vi.dynamicImportSettled();
    vi.doUnmock("./faro");
  });

  it("give a move one frame time, the 95th percentile of the gaps between its frames", async () => {
    vi.stubGlobal("__boot", { faroUrl: "/faro" });
    const { moveFrames, sendThrough } = await import("./timings");
    const sent: [string, number][] = [];
    sendThrough((name, ms) => sent.push([name, ms]));
    const move = moveFrames();

    let now = 1000;
    for (const gap of [0, ...Array<number>(18).fill(16), 100, 50]) move.frame((now += gap));
    move.end();
    move.end(); // a frame with no move running

    expect(sent).toEqual([["frame_time", 50]]);
  });

  it("are sent nowhere, with no SDK loaded, when the configuration names no collector", async () => {
    vi.useFakeTimers();
    vi.stubGlobal("__boot", { prefs: { opensOn: "kanban" } });
    const sdk = vi.fn();
    vi.doMock("./faro", () => ({ startFaro: sdk }));
    const { markDrawn } = await import("./boardMark");
    const { report, timeToPaint } = await import("./timings");

    markDrawn();
    report("view_switch", 12);
    timeToPaint("fly_to");
    await vi.dynamicImportSettled();
    await vi.advanceTimersByTimeAsync(5000);

    expect(sdk).not.toHaveBeenCalled();
    expect(posts).not.toHaveBeenCalled();
    vi.doUnmock("./faro");
  });

  it("are posted to the configured collector, those taken before the SDK loaded among them", async () => {
    vi.stubGlobal("__boot", { faroUrl: "/faro" });
    const { markDrawn } = await import("./boardMark");
    const { report } = await import("./timings");

    report("view_switch", 12);
    markDrawn();

    await vi.waitFor(
      () =>
        expect(posted().flatMap((m) => Object.keys(m.values))).toEqual(
          expect.arrayContaining(["board_drawn", "view_switch"]),
        ),
      { timeout: 20_000 },
    );
    expect(posted()).toContainEqual(expect.objectContaining({ type: "board", values: { view_switch: 12 } }));
    expect(posted()).toContainEqual(
      expect.objectContaining({ values: { board_drawn: expect.any(Number), board_framed: 1 } }),
    );
    // the page's id is what picks one load's values out of the collector's lines
    expect(JSON.parse(posts.mock.calls.find(([url]) => url === "/faro")![1].body as string).meta.page.id).toBeTruthy();
  });
});
