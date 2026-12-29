// @vitest-environment jsdom
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "./App";
import { BOARD_DRAWN } from "./shared/boardDrawn";
import { sendThrough } from "./shared/timings";
import type { HudStore } from "./render/hud";
import type { DagData } from "./features/dags/dagsModel";
import { LIFECYCLE_ROLES } from "./tests/lifecycleRoles";
import { card } from "./tests/cards";
import { relationsPage, tasksPage } from "./features/clusters/fixtures";
import { spelled } from "./tests/spelled";

// the canvas renderer needs a browser's 2D context; this one only hands the test the store the page reads
const held = vi.hoisted(() => ({
  store: undefined as HudStore | undefined,
  wantCounts: null as unknown as () => void,
}));
vi.mock("./render/renderer", async (original) => ({
  ...(await original<typeof import("./render/renderer")>()),
  renderer: (_canvas: HTMLCanvasElement, store: HudStore) => {
    held.store = store;
    return new Proxy({}, { get: (_, p) => (p === "wantCounts" ? held.wantCounts : () => undefined) });
  },
}));
// the SDK needs a browser's performance timeline; the timings it would send are read through `sendThrough`
vi.mock("./shared/faro", () => ({ startFaro: () => undefined }));
// the idle prefetch would still be importing views when an awaiting test's file tears down
vi.mock("./lazyViews", async (original) => ({
  ...(await original<typeof import("./lazyViews")>()),
  prefetchViews: () => () => {},
}));

let host: HTMLDivElement, root: Root, frames: FrameRequestCallback[];
const mounted = (selector: string) => host.querySelector(selector) !== null;
const frame = () => act(() => void frames.splice(0).forEach((f) => f(0)));
// React holds a render a lazy view's load schedules until the enclosing act ends, so a poll inside one act never sees it: each poll opens its own act
const marked = () => performance.getEntriesByName(BOARD_DRAWN).length > 0;

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  frames = [];
  vi.stubGlobal("requestAnimationFrame", (cb: FrameRequestCallback) => frames.push(cb));
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => new Response("{}", { status: 200 })),
  );
  performance.clearMarks(BOARD_DRAWN);
  localStorage.clear();
  history.replaceState(null, "", "/?view=star-map");
  host = document.body.appendChild(document.createElement("div"));
  root = createRoot(host);
});
afterEach(() => {
  act(() => root.unmount());
  host.remove();
  document.body.className = "";
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("the page's first tree", () => {
  it("tells a first-time user how to create a task when the board is empty", () => {
    act(() => root.render(<App />));
    act(() =>
      held.store!.set({
        tree: { states: ["To Do", "In Progress", "Done"], subs: {}, children: {} },
        dagData: { domains: [] } as unknown as DagData,
      }),
    );
    frame();

    const hint = host.querySelector('[aria-label="Get started"]')?.textContent ?? "";
    expect(hint).toContain("board_create");
    expect(hint).toContain("agent"); // an agent usually calls the board_create tool, and a person may use the Kanban's New task
    expect(hint).toContain("you can too");
    expect(hint).toContain("New task");
  });

  it("says nothing about an empty board while the first tree's cards are still loading", () => {
    act(() => root.render(<App />));
    act(() => held.store!.set({ tree: { states: ["To Do", "In Progress", "Done"], subs: {}, children: {} } }));
    frame();

    expect(mounted('[aria-label="Get started"]')).toBe(false);
  });

  it("mounts the navigator after the board-drawn mark, keeping its frame so the canvas is sized the same, and draws no right panel", () => {
    act(() => root.render(<App />));
    act(() => held.store!.set({ tree: { states: ["ready"], subs: {}, children: {} } }));

    // the Board is in the commit, not yet in a frame: its sizing needs the navigator, its contents wait
    expect(mounted("#nav")).toBe(true);
    expect(mounted("#nav .views")).toBe(false);
    expect(marked()).toBe(false);

    frame();

    expect(marked()).toBe(true);
    expect(mounted("#nav .views")).toBe(true);
    expect(mounted("#rail")).toBe(false);
    expect([...host.querySelectorAll("h3")].map((h) => h.textContent)).not.toContain("Recent");
  });

  it.each([
    { set: "one link", links: [{ text: "Build machines", url: "https://machines.example.com" }] },
    { set: "no link", links: undefined },
  ])("ends the list of views with the links the config names, each opening a new tab: $set", ({ links }) => {
    vi.stubGlobal("__boot", { links });
    act(() => root.render(<App />));
    act(() => held.store!.set({ tree: { states: ["ready"], subs: {}, children: {} } }));
    frame();

    const entries = [...host.querySelectorAll("#nav .views:not(.admin-sec) > :not(h3)")];
    expect(entries.map((e) => e.textContent)).toEqual([
      "Kanban",
      "Star Map",
      "Clusters",
      "Jobs",
      ...(links ? ["Build machines ↗"] : []),
    ]);
    const opened = [...host.querySelectorAll<HTMLAnchorElement>("#nav .views a")];
    expect(opened.map((a) => [a.getAttribute("href"), a.target])).toEqual(
      links ? [["https://machines.example.com", "_blank"]] : [],
    );
  });

  it("asks the Star Map for each machine's rows counted once a search is typed", async () => {
    held.wantCounts = vi.fn();
    act(() => root.render(<App />));
    act(() => held.store!.set({ tree: { states: ["ready"], subs: {}, children: {} } }));
    frame();
    await act(async () => {});
    expect(held.wantCounts).not.toHaveBeenCalled();

    const input = host.querySelector<HTMLInputElement>("#q")!;
    act(() => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(input, "run");
      input.dispatchEvent(new Event("input", { bubbles: true }));
    });

    expect(held.wantCounts).toHaveBeenCalled();
  });

  it("counts on the Kanban entry only the cards the Kanban draws, no Done ones", () => {
    const now = Date.now() / 1000;
    act(() => root.render(<App />));
    act(() =>
      held.store!.set({
        tree: { states: ["ready"], subs: {}, children: {} },
        roles: LIFECYCLE_ROLES,
        cards: [
          card("T-1", "ready", { entered: now }),
          card("T-2", "done", { entered: now }),
          card("T-3", "done", { entered: now - 3 * 86400 }),
        ],
      }),
    );
    frame();

    expect(host.querySelector('#nav [title="Kanban"] .n')?.textContent).toBe("1");
  });

  it("mounts them anyway when no board arrives, so a stream that never answers still shows its status", () => {
    vi.useFakeTimers();
    act(() => root.render(<App />));
    expect(mounted("#nav .views")).toBe(false);

    act(() => void vi.advanceTimersByTime(2000));

    expect(mounted("#nav .views")).toBe(true);
  });
});

describe("a view switch", () => {
  it("is timed from the click to the second frame after it, and a click on the view showing is not", () => {
    vi.stubGlobal("__boot", { faroUrl: "/faro" });
    const sent: string[] = [];
    sendThrough((name) => sent.push(name));
    act(() => root.render(<App />));
    act(() => held.store!.set({ tree: { states: ["ready"], subs: {}, children: {} } }));
    for (let i = 0; i < 12; i++) frame();
    sent.length = 0;
    const click = (title: string) =>
      act(() => host.querySelector<HTMLButtonElement>(`#nav button[title="${title}"]`)!.click());

    click("Admin");
    frame();
    expect(sent).not.toContain("view_switch");
    frame();
    expect(sent.filter((n) => n === "view_switch")).toHaveLength(1);

    click("Admin");
    for (let i = 0; i < 12; i++) frame();
    expect(sent.filter((n) => n === "view_switch")).toHaveLength(1);
  });

  it.each([
    ["once", "", 1],
    ["not at all when the page was hidden meanwhile", "hidden", 0],
    ["not at all when the reader left before it drew", "left", 0],
  ])("reports the first paint of Clusters %s", async (_name, meanwhile, samples) => {
    vi.stubGlobal("__boot", { faroUrl: "/faro" });
    // jsdom has none, and the Admin view's theme preview watches its size
    vi.stubGlobal(
      "ResizeObserver",
      class {
        observe() {}
        disconnect() {}
      },
    );
    vi.mocked(fetch).mockImplementation(async (url) =>
      String(url).startsWith("/api/v1/tasks?")
        ? Response.json(spelled(tasksPage([])))
        : String(url).startsWith("/api/v1/taskRelations?")
          ? Response.json(relationsPage([]))
          : new Response("{}"),
    );
    const sent: string[] = [];
    sendThrough((name) => sent.push(name));
    act(() => root.render(<App />));
    act(() => held.store!.set({ tree: { states: ["ready"], subs: {}, children: {} }, roles: LIFECYCLE_ROLES }));
    for (let i = 0; i < 12; i++) frame();
    const click = (title: string) =>
      act(() => host.querySelector<HTMLButtonElement>(`#nav button[title="${title}"]`)!.click());

    click("Clusters");
    if (meanwhile === "hidden") {
      Object.defineProperty(document, "visibilityState", { get: () => "hidden", configurable: true });
      document.dispatchEvent(new Event("visibilitychange"));
      delete (document as { visibilityState?: string }).visibilityState;
    }
    if (meanwhile === "left") click("Admin");
    await import("./features/clusters/Clusters"); // a loaded machine takes seconds to load the view's code
    await vi.waitFor(
      () => {
        frame();
        expect(mounted("#cl .cl-note")).toBe(true);
      },
      { timeout: 20_000 }, // only a hang guard
    );
    for (let i = 0; i < 12; i++) frame();
    click("Admin");
    click("Clusters");
    for (let i = 0; i < 12; i++) frame();

    expect(sent.filter((n) => n === "clusters_paint")).toHaveLength(samples);
  });
});
