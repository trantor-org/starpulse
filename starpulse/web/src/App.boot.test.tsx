// @vitest-environment jsdom
// @ts-expect-error Vitest runs this test in Node; production source stays browser-only.
import { readFileSync } from "node:fs";
// @ts-expect-error Same Node-only import: jsdom swaps the global URL for one readFileSync refuses.
import { URL as NodeURL } from "node:url";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { BOARD_DRAWN } from "./shared/boardMark";

const made = vi.hoisted(() => ({ renderers: 0, spy: {} as Record<string, ReturnType<typeof vi.fn>> }));
vi.mock("./render/renderer", () => ({
  renderer: () => {
    made.renderers++;
    made.spy = { start: vi.fn(), stop: vi.fn(), show: vi.fn(), follow: vi.fn(), refresh: vi.fn(), fitView: vi.fn(), go: vi.fn() };
    return made.spy;
  },
}));
const feeds = vi.hoisted(() => ({ spy: {} as Record<string, ReturnType<typeof vi.fn>> }));
vi.mock("./render/boardFeed", () => ({
  boardFeed: () => {
    feeds.spy = { start: vi.fn(), stop: vi.fn(), refresh: vi.fn(), follow: vi.fn(), wantJobs: vi.fn() };
    return feeds.spy;
  },
}));
vi.mock("./lazyViews", () => ({
  Kanban: () => <div id="kb" />,
  Clusters: () => <div id="cl" />,
  Dags: () => <div id="dg" />,
  AdminPage: () => <div id="admin" />,
  OrbitCard: () => <div id="og" />,
  prefetchViews: () => () => {},
}));

const page = readFileSync(new NodeURL("../index.html", import.meta.url), "utf8");
const frames = page.slice(page.indexOf("<body>") + 6, page.indexOf('<script type="module"'));

let root: Root;
beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  vi.resetModules();
  made.renderers = 0;
  vi.stubGlobal("fetch", vi.fn(async () => new Response("{}", { status: 200 })));
  localStorage.clear();
  history.replaceState(null, "", "/?view=star-map");
  document.body.innerHTML = frames;
  performance.mark(BOARD_DRAWN); // the page mounts after its first frame
});
afterEach(() => {
  act(() => root.unmount());
  document.body.innerHTML = "";
  performance.clearMarks(BOARD_DRAWN);
  vi.unstubAllGlobals();
});

describe("the page mounted over a booted renderer", () => {
  it("adopts the booted renderer, canvas and store instead of making its own, and leaves it running when it unmounts", async () => {
    const { boot } = await import("./boot");
    const { App } = await import("./App");
    const held = boot(vi.fn());
    const canvas = document.getElementById("c");
    root = createRoot(document.getElementById("root")!);

    await act(async () => root.render(<App />));

    expect(made.renderers).toBe(1);
    expect(made.spy.start).toHaveBeenCalledTimes(1);
    expect(document.querySelectorAll("canvas")).toHaveLength(1);
    expect(document.getElementById("c")).toBe(canvas);
    expect(document.querySelectorAll("#tip, #panel")).toHaveLength(2);
    expect(document.querySelector("#nav .views")).not.toBeNull();

    act(() => held.store.set({ stats: "3 tasks" }));
    expect(document.querySelector("#nav .sub")!.textContent).toContain("3 tasks");

    act(() => root.unmount());
    expect(made.spy.stop).not.toHaveBeenCalled();
    root = createRoot(document.getElementById("root")!);
  });
});

describe("the page mounted over a feed, on a view other than the Star Map", () => {
  const node = (title: string) => [...document.querySelectorAll<HTMLElement>("#nav section.views:not(.admin-sec) .node")].find((n) => n.title === title)!;
  const select = async (title: string) => {
    await act(async () => node(title).click());
    await act(async () => { for (let i = 0; i < 10; i++) await new Promise((r) => requestAnimationFrame(r)); });
  };
  const mountOn = async (address: string) => {
    history.replaceState(null, "", address);
    const { boot } = await import("./boot");
    const { App } = await import("./App");
    const held = boot(vi.fn());
    root = createRoot(document.getElementById("root")!);
    await act(async () => root.render(<App />));
    return held;
  };

  it("builds no Star Map renderer and asks for no jobs while the Kanban is selected", async () => {
    await mountOn("/?view=kanban");

    expect(made.renderers).toBe(0);
    expect(feeds.spy.start).toHaveBeenCalledTimes(1);
    expect(feeds.spy.wantJobs).not.toHaveBeenCalled();
  });

  it("asks the feed for the jobs when the Jobs view is selected, and builds the Star Map only when it is selected", async () => {
    const held = await mountOn("/?view=kanban");
    const feed = feeds.spy;

    await select("Jobs");
    expect(feed.wantJobs).toHaveBeenCalledTimes(1);
    expect(feed.follow).toHaveBeenLastCalledWith("kanban");
    expect(made.renderers).toBe(0);

    await select("Star Map");
    expect(made.renderers).toBe(1);
    expect(feed.stop).toHaveBeenCalledTimes(1);
    expect(held.feed).toBeNull();
    expect(made.spy.show).toHaveBeenLastCalledWith(true);
    expect(made.spy.follow).toHaveBeenLastCalledWith("star-map");
  });
});
