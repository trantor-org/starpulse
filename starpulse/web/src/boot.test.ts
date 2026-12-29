// @vitest-environment jsdom
// @ts-expect-error Vitest runs this test in Node; production source stays browser-only.
import { readFileSync } from "node:fs";
// @ts-expect-error Same Node-only import: jsdom swaps the global URL for one readFileSync refuses.
import { URL as NodeURL } from "node:url";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { BOARD_DRAWN } from "./shared/boardMark";
import { detailOf, wholeOf } from "./tests/taskViewFixtures";
import { spelled } from "./tests/spelled";

// the renderer needs a browser's 2D context, and the feed opens a stream; these record how the page started them
const made = vi.hoisted(() => ({ calls: [] as unknown[][], spy: {} as Record<string, ReturnType<typeof vi.fn>> }));
const feeds = vi.hoisted(() => ({ calls: [] as unknown[][], spy: {} as Record<string, ReturnType<typeof vi.fn>> }));
const views = vi.hoisted(() => ({ load: vi.fn() }));
vi.mock("./render/hudViews", () => ({ loadHudViews: views.load }));
vi.mock("./render/renderer", () => ({
  renderer: (...args: unknown[]) => {
    made.calls.push(args);
    made.spy = { start: vi.fn(), stop: vi.fn(), show: vi.fn(), follow: vi.fn(), refresh: vi.fn() };
    return made.spy;
  },
}));
vi.mock("./render/boardFeed", () => ({
  boardFeed: (...args: unknown[]) => {
    feeds.calls.push(args);
    feeds.spy = { start: vi.fn(), stop: vi.fn(), refresh: vi.fn(), wantJobs: vi.fn() };
    return feeds.spy;
  },
}));

const page = readFileSync(new NodeURL("../index.html", import.meta.url), "utf8");
const frames = page.slice(page.indexOf("<body>") + 6, page.indexOf('<script type="module"'));

let rafs: FrameRequestCallback[];
const frame = () => rafs.splice(0).forEach((f) => f(0));
const marked = () => performance.getEntriesByName(BOARD_DRAWN).length > 0;
const hud = async () => (await import("./boot")).booted()!.store;

beforeEach(() => {
  vi.resetModules();
  made.calls.length = 0;
  feeds.calls.length = 0;
  views.load.mockReset();
  rafs = [];
  vi.stubGlobal("requestAnimationFrame", (cb: FrameRequestCallback) => rafs.push(cb));
  performance.clearMarks(BOARD_DRAWN);
  localStorage.clear();
  history.replaceState(null, "", "/?view=star-map");
  document.body.innerHTML = frames;
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("the page's boot", () => {
  it("starts the renderer on the frames index.html carries, before any React tree exists", async () => {
    const mount = vi.fn();
    const { boot } = await import("./boot");
    boot(mount);

    const [canvas, , els] = made.calls[0] as [HTMLCanvasElement, unknown, { tip: HTMLElement; panel: HTMLElement }];
    expect(canvas).toBe(document.getElementById("c"));
    expect(els.tip).toBe(document.getElementById("tip"));
    expect(els.panel).toBe(document.getElementById("panel"));
    expect(made.spy.start).toHaveBeenCalledTimes(1);
    expect(feeds.calls, "the Star Map's renderer reads the stream itself").toEqual([]);
    expect(mount).not.toHaveBeenCalled();
  });

  it("starts a bare address's Star Map by the display choices the server wrote into the page, without waiting for the settings read", async () => {
    history.replaceState(null, "", "/");
    const keep = { keep: "hours", hours: 6 };
    vi.stubGlobal("__boot", { prefs: { opensOn: "star-map", scale: 110 }, board: { starmap: keep, kanban: keep } });
    vi.stubGlobal(
      "fetch",
      vi.fn(() => new Promise<Response>(() => {})),
    );
    const { boot } = await import("./boot");

    boot(vi.fn());
    await Promise.resolve();
    await Promise.resolve();

    expect(made.calls).toHaveLength(1);
    const prefs = made.calls[0]![3] as () => { scale: number },
      keeps = made.calls[0]![5] as () => object;
    expect(prefs().scale).toBe(110);
    expect(keeps()).toMatchObject({ starmap: keep });
  });

  it("rewrites a retired ?view=dags address to ?view=jobs before anything reads it", async () => {
    history.replaceState(null, "", "/?view=dags&demo");
    const { boot } = await import("./boot");

    boot(vi.fn());

    expect(location.search).toBe("?demo&view=jobs");
  });

  it("reads no task's detail, rows, moves or spend on a page load whose address names no task", async () => {
    history.replaceState(null, "", "/?view=kanban");
    const asked: string[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) => {
        asked.push(url);
        return new Response("{}");
      }),
    );
    const { boot } = await import("./boot");

    boot(vi.fn());
    await new Promise((resolve) => setTimeout(resolve, 0));

    expect(asked.filter((url) => /^\/api\/v1\/(tasks\/|spend)/.test(url))).toEqual([]);
  });

  it("reads the record of a task the address names at boot, before the board's snapshot or any React fetch", async () => {
    history.replaceState(null, "", "/?view=kanban&task=TASK-9");
    const asked: string[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) => {
        asked.push(url);
        return new Response(JSON.stringify(spelled({ rows: [] })));
      }),
    );
    const { boot } = await import("./boot");

    const held = boot(vi.fn());

    expect(feeds.calls).toHaveLength(1);
    expect(asked).toEqual([
      "/api/v1/admin",
      "/api/v1/tasks/TASK-9/record",
      "/api/v1/spend?view=FULL&filter=taskId%3DTASK-9",
    ]);
    expect(held.records.fresh("TASK-9")).toBeDefined();
  });

  it("adopts the record read the page's head started, instead of asking for it again", async () => {
    history.replaceState(null, "", "/?view=kanban&task=TASK-9");
    const fetched = vi.fn();
    vi.stubGlobal("fetch", fetched);
    vi.stubGlobal("__earlyRecord", {
      id: "TASK-9",
      read: Promise.resolve(new Response(JSON.stringify(spelled(wholeOf(detailOf({ title: "early" })))))),
      comments: Promise.resolve(
        Response.json(
          spelled({ nextPageToken: "", comments: [{ at: "2026-10-26T10:00:00Z", actor: "Adin", text: "hi" }] }),
        ),
      ),
    });
    const { boot } = await import("./boot");

    const held = boot(vi.fn());

    expect(await held.records.fresh("TASK-9")!.read).toMatchObject({ task: { title: "early" }, rows: [] });
    const { openComments } = await import("./features/kanban/taskViewModel");
    expect(await openComments("TASK-9")).toEqual([{ created: "2026-10-26T10:00:00.000Z", author: "Adin", text: "hi" }]);
    expect(fetched.mock.calls.map(([url]) => url)).toEqual([
      "/api/v1/admin",
      "/api/v1/spend?view=FULL&filter=taskId%3DTASK-9",
    ]);
  });

  it("reads the settings every device shares once, and no record when the address names no task", async () => {
    const fetched = vi.fn();
    vi.stubGlobal("fetch", fetched);
    const { boot } = await import("./boot");

    boot(vi.fn());

    expect(fetched.mock.calls.map(([url]) => url)).toEqual(["/api/v1/admin"]);
  });

  it("marks as the renderer first draws, then mounts the page once that draw is shown", async () => {
    const mount = vi.fn();
    const { boot } = await import("./boot");
    boot(mount);
    const onDrawn = made.calls[0][4] as () => void;

    onDrawn();
    expect(marked()).toBe(true);

    frame();
    expect(mount).not.toHaveBeenCalled();

    frame();
    expect(mount).toHaveBeenCalledTimes(1);
  });

  it("mounts the page when no board arrives, so a stream that never answers still shows its status", async () => {
    vi.useFakeTimers();
    const mount = vi.fn(),
      preload = vi.fn();
    const { boot } = await import("./boot");
    boot(mount, preload);

    vi.advanceTimersByTime(2000);

    expect(preload, "the Star Map is the Board's own frame, so no view loads ahead").not.toHaveBeenCalled();
    expect(mount).toHaveBeenCalledTimes(1);
    expect(marked()).toBe(false);
  });

  it("builds no Star Map renderer when the page opens on another view: a feed reads the board, the view's chunk loads and the page mounts without waiting for it, and the page marks when the board arrives", async () => {
    history.replaceState(null, "", "/?view=kanban");
    const mount = vi.fn(),
      preload = vi.fn();
    const { boot } = await import("./boot");
    const held = boot(mount, preload);

    expect(
      preload,
      "the view's own chunk is asked for now, not once the page's first render reaches it",
    ).toHaveBeenCalledExactlyOnceWith("kanban");
    expect(made.calls, "no renderer is built, so no layout, canvas draw or frame loop runs").toEqual([]);
    expect(held.renderer).toBeNull();
    expect(held.feed).toBe(feeds.spy);
    expect(feeds.spy.start).toHaveBeenCalledTimes(1);
    expect(feeds.calls[0].slice(3), "the feed reads the Kanban's lighter view and asks for no jobs").toEqual([
      false,
      "kanban",
    ]);
    for (const id of ["c", "tip", "panel", "crumb"])
      expect(document.getElementById(id)!.classList.contains("off")).toBe(true);
    expect(mount, "the view's chunks load beside the snapshot, not behind it").toHaveBeenCalledTimes(1);
    expect(marked()).toBe(false);
    expect(
      document.getElementById("root")!.style.visibility,
      "the page's empty counts are not painted ahead of the snapshot",
    ).toBe("hidden");

    (await hud()).set({ tree: { states: ["ready"], subs: {}, children: {} } });
    frame();
    expect(marked(), "a Board with no cards in it yet is not the Kanban's first draw").toBe(false);

    // the Kanban marks its own frame, once its cards are in it
    (await import("./shared/boardMark")).markDrawn();

    expect(document.getElementById("root")!.style.visibility).toBe("");
    expect(mount).toHaveBeenCalledTimes(1);
  });

  it("asks the Jobs view's feed for the jobs read, and no other view's", async () => {
    history.replaceState(null, "", "/?view=jobs");
    const { boot } = await import("./boot");
    boot(vi.fn(), vi.fn());

    expect(made.calls).toEqual([]);
    expect(feeds.calls[0].slice(3)).toEqual([true, "kanban"]);
  });

  it("builds the renderer once, when the Star Map is first selected, and hands the stream over from the feed", async () => {
    history.replaceState(null, "", "/?view=kanban");
    const { boot } = await import("./boot");
    const held = boot(vi.fn(), vi.fn());
    const feed = feeds.spy;

    const star = held.star();

    expect(made.calls).toHaveLength(1);
    expect(made.calls[0][4], "the Star Map built after the page mounted marks nothing").toBeUndefined();
    expect(made.spy.start).toHaveBeenCalledTimes(1);
    expect(feed.stop).toHaveBeenCalledTimes(1);
    expect(held.feed).toBeNull();
    expect(held.renderer).toBe(star);
    expect(held.star()).toBe(star);
    expect(made.calls).toHaveLength(1);
  });

  it("asks for the page, the view's chunk and the card models before the feed is built, so their fetches run beside it", async () => {
    history.replaceState(null, "", "/?view=kanban");
    const built: number[] = [],
      note = () => built.push(feeds.calls.length);
    const mount = vi.fn(note),
      preload = vi.fn(note);
    views.load.mockImplementation(note);
    const { boot } = await import("./boot");
    boot(mount, preload);

    expect(built).toEqual([0, 0, 0]);
  });

  it("shows the page of another view when no board arrives, so a stream that never answers still shows its status", async () => {
    vi.useFakeTimers();
    history.replaceState(null, "", "/?view=kanban");
    const { boot } = await import("./boot");
    boot(vi.fn(), vi.fn());
    expect(document.getElementById("root")!.style.visibility).toBe("hidden");

    vi.advanceTimersByTime(2000);

    expect(document.getElementById("root")!.style.visibility).toBe("");
  });

  it.each([
    ["an address naming it", () => history.replaceState(null, "", "/?view=star-map")],
    ["a bare address while Opens on is the Star Map", () => history.replaceState(null, "", "/")],
  ])("builds no Star Map at phone width for %s", async (_name, address) => {
    vi.stubGlobal("matchMedia", (query: string) => ({ matches: query === "(max-width: 900px)" }));
    address();
    const { boot } = await import("./boot");
    boot(vi.fn());

    expect(made.calls, "no Star Map is built at phone width").toEqual([]);
    expect(document.getElementById("c")!.classList.contains("off")).toBe(true);
    expect(feeds.spy.start).toHaveBeenCalledTimes(1);
  });

  it("waits for the Admin's choice before a bare address builds the Star Map or reads the board, and falls back to the default when the server is silent", async () => {
    vi.useFakeTimers();
    vi.stubGlobal(
      "fetch",
      vi.fn(() => new Promise(() => {})),
    );
    history.replaceState(null, "", "/");
    const { boot } = await import("./boot");
    boot(vi.fn(), vi.fn());

    await vi.advanceTimersByTimeAsync(1999);
    expect(made.calls).toEqual([]);
    expect(feeds.calls).toEqual([]);

    await vi.advanceTimersByTimeAsync(1);
    expect(made.calls).toHaveLength(1);
  });

  it("opens a bare address on the view the Admin chose, with no Star Map built", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response(JSON.stringify(spelled({ prefs: { opensOn: "kanban" } })))),
    );
    history.replaceState(null, "", "/");
    const { boot } = await import("./boot");
    const preload = vi.fn();
    const held = boot(vi.fn(), preload);
    await held.admin.loaded;
    await Promise.resolve();

    expect(made.calls).toEqual([]);
    expect(preload).toHaveBeenCalledExactlyOnceWith("kanban");
    expect(feeds.spy.start).toHaveBeenCalledTimes(1);
  });

  it("holds what the page adopts: the store, the Admin's preferences and the renderer", async () => {
    const { boot, booted } = await import("./boot");
    expect(booted()).toBeNull();
    const held = boot(vi.fn());

    expect(booted()).toBe(held);
    expect(held.renderer).toBe(made.spy);
    expect(held.feed).toBeNull();
  });
});
