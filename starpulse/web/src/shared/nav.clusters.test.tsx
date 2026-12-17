// @vitest-environment jsdom
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "../App";
import { BOARD_DRAWN } from "./boardDrawn";
import { clustersRead } from "../features/clusters/fixtures";
import { card } from "../tests/cards";
import { LIFECYCLE_ROLES } from "../tests/lifecycleRoles";
import { sseBody } from "../tests/sseBody";
import { detailOf, record } from "../tests/taskViewFixtures";
import type { HudStore } from "../render/hud";

// the canvas renderer needs a browser's 2D context; the navigator around it does not. It hands the HUD store to the test.
const stores: HudStore[] = [];
vi.mock("../render/renderer", async (original) => ({
  ...(await original<typeof import("../render/renderer")>()),
  renderer: (_canvas: unknown, store: HudStore) => {
    stores.push(store);
    return new Proxy({}, { get: () => () => {} });
  },
}));

let host: HTMLDivElement, root: Root;
const q = (sel: string) => host.querySelector<HTMLElement>(sel);
const views = () => [...host.querySelectorAll<HTMLElement>("#nav section.views:not(.admin-sec) .node")];
const settle = () => act(async () => { for (let i = 0; i < 10; i++) await new Promise((r) => requestAnimationFrame(r)); });

const start = async (search: string) => {
  history.replaceState(null, "", `/${search}`);
  host = document.body.appendChild(document.createElement("div"));
  await import("../features/clusters/Clusters");
  await import("../templates/kanban/Kanban");
  await (await import("../render/hudViews")).loadHudViews();
  root = createRoot(host);
  performance.mark(BOARD_DRAWN); // a page past its first frame: the navigator is filled
  await act(async () => root.render(<App />));
  act(() => stores[0].set({ tree: { states: ["ready"], subs: {}, children: {} }, roles: LIFECYCLE_ROLES, cards: [card("TASK-12", "ready")] }));
  await settle();
};

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  vi.stubGlobal("fetch", vi.fn(async (url: string) => (url === "/api/views/clusters/model" ? new Response(JSON.stringify(clustersRead()), { status: 200 }) : url.startsWith("/api/tasks/") ? new Response(JSON.stringify(detailOf(record)), { status: 200 }) : new Response("{}", { status: 200 }))));
  localStorage.clear();
  stores.length = 0;
});
afterEach(() => {
  act(() => root.unmount());
  host.remove();
  document.body.className = "";
  performance.clearMarks(BOARD_DRAWN);
  vi.unstubAllGlobals();
});

describe("the navigator's Clusters entry", () => {
  beforeEach(() => start("?view=star-map"));

  it("lists the views as Kanban, Star Map, Clusters, Jobs, Clusters with a sector glyph and its name", () => {
    expect(views().map((n) => n.title)).toEqual(["Kanban", "Star Map", "Clusters", "Jobs"]);
    const clusters = views()[2];
    expect(clusters.querySelector(".t")!.textContent).toBe("Clusters");
    const glyph = clusters.querySelector("svg.cl-glyph")!;
    expect(glyph.getAttribute("width")).toBe("14");
    expect(glyph.querySelectorAll("circle")).toHaveLength(1);
    expect(glyph.querySelector("path")!.getAttribute("d")!.match(/M/g)).toHaveLength(4);
  });

  it("opens the view at its click, marks the entry and the address, and leaves the Star Map's search out of the navigator", async () => {
    await act(async () => views()[2].click());
    await settle();

    expect(q("#cl")).not.toBeNull();
    expect(views()[2].className).toContain("on here");
    expect(location.search).toBe("?view=clusters");
    expect(q("#q")).toBeNull();
  });
});

describe("?view=clusters", () => {
  it("opens the Clusters view and draws what the server's model holds", async () => {
    await start("?view=clusters");

    expect(views()[2].className).toContain("on here");
    expect(q("#cl-crumb")!.textContent).toContain("9 open · 6 linked");
    expect(host.querySelectorAll("#cl .cell")).toHaveLength(6);
  });
});

describe("the Clusters view's navigator and rail", () => {
  const rail = () => q("#rail")!.textContent;

  it("draws Biggest blockers under the views, in place of the search, and the rail reads only Open incidents, none", async () => {
    await start("?view=clusters");

    expect(q("#q")).toBeNull();
    expect([...host.querySelectorAll("#nav .leaderboard .lb-row .id")].map((e) => e.textContent)).toEqual(["TASK-10", "TASK-11", "TASK-20"]);
    expect(rail()).toBe("Open incidentsnone");
  });

  it("lights a hovered row's chain in the chart", async () => {
    await start("?view=clusters");
    await act(async () => void host.querySelectorAll("#nav .lb-row")[1].dispatchEvent(new PointerEvent("pointerover", { bubbles: true })));

    expect([...host.querySelectorAll('#cl .star.hot')].map((e) => e.getAttribute("data-id"))).toEqual(["TASK-11"]);
  });

  it("lists each open incident's owner in the rail, as a row that opens the task, and not a finished one", async () => {
    await start("?view=clusters");
    act(() => stores[0].set({ cards: [card("TASK-12", "ready", { labels: ["incident"] }), card("TASK-13", LIFECYCLE_ROLES.done!, { labels: ["incident"] }), card("TASK-14", "ready")] }));
    await settle();

    expect([...host.querySelectorAll("#rail .inc")].map((e) => e.textContent)).toEqual(["TASK-12"]);
    expect(rail()).not.toContain("none");
    await act(async () => void host.querySelector("#rail .inc")!.dispatchEvent(new MouseEvent("click", { bubbles: true })));
    expect(q("#kbm [role=dialog]")!.getAttribute("aria-label")).toContain("TASK-12");
  });

  it("removes an incident's sector and reads none in the rail when its owner closes while drawn", async () => {
    const tasks = sseBody();
    let read = clustersRead();
    vi.stubGlobal("fetch", vi.fn(async (url: string) => (url === "/api/views/clusters/model" ? Response.json(read) : url.startsWith("/api/tasks?from=") ? tasks.response : new Response("{}", { status: 200 }))));
    await start("?view=clusters");
    act(() => stores[0].set({ cards: [card("TASK-20", "review", { labels: ["incident"] })] }));
    await settle();
    expect([...host.querySelectorAll("#rail .inc")].map((e) => e.textContent)).toEqual(["TASK-20"]);
    expect(host.querySelectorAll("#cl .groups .sector")).toHaveLength(2);

    // the owner closes: the Board's stream moves its card, and the Tasks stream shows the chart a state change, which reads the model again
    read = { ...read, position: 2, model: { ...read.model, sectors: [read.model.sectors[0]] } };
    act(() => stores[0].set({ cards: [card("TASK-20", LIFECYCLE_ROLES.done!, { labels: ["incident"] })] }));
    await act(async () => tasks.send({ position: 2, id: "TASK-20", event: null, card: { id: "TASK-20", state: LIFECYCLE_ROLES.done, type: "story", dependencies: [], finishedDependencies: [] } }));
    await settle();

    expect(q('#cl .star[data-id="TASK-20"]')).toBeNull();
    expect(host.querySelectorAll("#cl .groups .sector")).toHaveLength(1);
    expect(rail()).toBe("Open incidentsnone");
  });

  it("keeps the recent events in the rail on the other views", async () => {
    await start("?view=star-map");

    expect(rail()).toContain("Recent");
    expect(rail()).not.toContain("Open incidents");
  });
});

describe("a leaf of the Clusters view", () => {
  it("opens the Kanban's task modal over the view, which keeps its drill, and Escape closes it back to the same drill", async () => {
    await start("?view=clusters");
    const click = (el: Element) => act(async () => void el.dispatchEvent(new MouseEvent("click", { bubbles: true })));
    await click(q('#cl .star[data-id="TASK-13"]')!);
    await click(q('#cl .star[data-id="TASK-11"]')!);
    expect(q("#kbm")).toBeNull();

    await click(q('#cl .star[data-id="TASK-12"]')!);
    expect(q("#kbm [role=dialog]")!.getAttribute("aria-label")).toContain("TASK-12");
    expect(q("#cl-crumb")!.textContent).toContain("Clusters › m-500 › 11");

    await act(async () => void dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true })));
    expect(q("#kbm")).toBeNull();
    expect(q("#cl-crumb")!.textContent).toContain("Clusters › m-500 › 11");
  });
});
