// @vitest-environment jsdom
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "../App";
import { BOARD_DRAWN } from "./boardDrawn";
import type { DagData } from "../features/dags/dagsModel";
import type { HudStore } from "../render/hud";

// the canvas renderer needs a browser's 2D context; the navigator around it does not. It hands the HUD store to the test, which writes what a snapshot would.
const stores: HudStore[] = [];
vi.mock("../render/renderer", async (original) => ({
  ...(await original<typeof import("../render/renderer")>()),
  renderer: (_canvas: unknown, store: HudStore) => {
    stores.push(store);
    return new Proxy({}, { get: () => () => {} });
  },
}));

const dagData: DagData = {
  now: 100, facts: {},
  dags: [
    { name: "runs/pr-watch", status: "succeeded", runId: "", startedAt: "", finishedAt: "1970-01-01T00:01:00Z", schedule: [], stats: null, rerun: null, startUrl: "", steps: [{ name: "scan", depends: [], status: "succeeded", kind: null, precondition: null, lock: null, last: [] }], pool: "runs/main" },
    { name: "runs/sweep", status: "not_started", runId: "", startedAt: "", finishedAt: "", schedule: [], stats: null, rerun: null, startUrl: "", steps: [{ name: "scan", depends: [], status: "not_started", kind: null, precondition: null, lock: null, last: [] }] },
  ],
  domains: [{ name: "Board", dags: [{ name: "runs/pr-watch" }, { name: "runs/sweep" }] }],
  pools: [{ name: "runs/main", cap: 2, running: 1, queued: 0 }],
  cues: [],
  flows: [],
};

let host: HTMLDivElement, root: Root;
const q = (sel: string) => host.querySelector<HTMLElement>(sel);
const views = () => [...host.querySelectorAll<HTMLElement>("#nav section.views:not(.admin-sec) .node")];
const dagsNode = () => views().find((n) => n.title === "Jobs")!;
/** Passes the reveal frames after a switch, when the page's own render catches up with the view already shown. */
const settle = () => act(async () => { for (let i = 0; i < 10; i++) await new Promise((r) => requestAnimationFrame(r)); });
/** Clicks a view's entry and lets the page catch up. */
const open = async (node: HTMLElement) => { await act(async () => node.click()); await settle(); };

beforeEach(async () => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  // the Jobs page reads its jobs once and holds the subscription open
  vi.stubGlobal("fetch", vi.fn(async (url: string) => (url === "/api/jobs" ? Response.json({ position: 1, items: dagData.dags, error: null }) : url === "/graphql" ? new Promise<Response>(() => {}) : new Response("{}", { status: 200 }))));
  localStorage.clear();
  stores.length = 0;
  history.replaceState(null, "", "/?view=constellation");
  host = document.body.appendChild(document.createElement("div"));
  // the views load on demand: have this one loaded, so a mount that opens it draws it at once
  await import("../features/dags/Dags");
  await (await import("../render/hudViews")).loadHudViews();
  root = createRoot(host);
  performance.mark(BOARD_DRAWN); // a page past its first frame: the navigator is filled
  await act(async () => root.render(<App />));
  act(() => stores[0].set({ dags: dagData.dags.map((d) => d.name), dagData, pools: dagData.pools }));
});
afterEach(() => {
  act(() => root.unmount());
  host.remove();
  document.body.className = "";
  performance.clearMarks(BOARD_DRAWN);
  vi.unstubAllGlobals();
});

describe("the navigator's DAGs entry", () => {
  it("lists DAGs under Views, after Kanban, with the constellation glyph and the DAG count", () => {
    expect(views().slice(0, 3).map((n) => n.title)).toEqual(["Star Map", "Kanban", "Jobs"]);
    expect(dagsNode().querySelectorAll("svg.dg-glyph circle")).toHaveLength(4);
    expect(dagsNode().querySelector(".n")!.textContent).toBe("2");
  });

  it("shows the DAGs view at its click, then marks it in the navigator and the address once the page catches up", async () => {
    await act(async () => dagsNode().click());

    expect(q("#dg")).not.toBeNull();
    expect(q("#dg header .title")!.textContent).toBe("Jobs");
    const surface = q('.kept[data-view="jobs"]')!;
    expect(surface.hasAttribute("inert")).toBe(false);
    expect((surface.firstElementChild as HTMLElement).style.opacity).not.toBe("0");
    expect(q("#c")!.classList.contains("off")).toBe(true);
    expect(location.search).toBe("?view=constellation");

    await settle();
    expect(dagsNode().className).toContain("on here");
    expect(location.search).toBe("?view=jobs");
  });
});

describe("the DAGs view's navigator", () => {
  beforeEach(() => open(dagsNode()));

  it("shows the DAG filter and the Queues and Run-hours cards, and not the Star Map's layers, DAG domains or search", () => {
    expect(q("#queues")!.textContent).toContain("main");
    expect([...host.querySelectorAll("#nav section.card h3")].map((h) => h.textContent)).toEqual(["Queues", "Run-hours"]);
    expect(q("#layers")).toBeNull();
    expect(q("#cons")).toBeNull();
    expect(q("#q")).toBeNull();
    expect(q("#nav .note")).toBeNull();
  });

  it("holds the DAG filter below the views and above the cards, and the canvas holds none", () => {
    const filter = q("#nav #dgq")!;

    expect(filter.getAttribute("aria-label")).toContain("jobs");
    expect(q("#dg #dgq")).toBeNull();
    expect(filter.compareDocumentPosition(q("#nav section.card")!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it("narrows the DAGs the view draws as the navigator's filter is typed in, and leaves with the view", async () => {
    const rowNames = () => [...host.querySelectorAll<HTMLElement>("#dg .drow .nm")].map((e) => e.textContent);
    const type = (v: string) => act(() => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(q("#dgq"), v);
      q("#dgq")!.dispatchEvent(new Event("input", { bubbles: true }));
    });

    expect(rowNames().sort()).toEqual(["pr-watch", "sweep"]);
    type("sweep");
    expect(rowNames()).toEqual(["sweep"]);
    const kanban = views().find((n) => n.title === "Kanban")!;
    await open(kanban);
    expect(q("#dgq")).toBeNull();
  });

  it("draws no legend in the rail", () => {
    expect(q("#legend")).toBeNull();
  });
});

describe("the Star Map's navigator", () => {
  it("lists no DAGs and no Queues", () => {
    expect(q("#cons")).toBeNull();
    expect(q("#queues")).toBeNull();
    expect(q("#legend")).toBeNull();
    expect([...host.querySelectorAll("#nav h3")].map((h) => h.textContent)).toEqual(["Views"]);
  });

  it("names no DAG in its search, and finds none", () => {
    expect(q("#q")!.getAttribute("aria-label")).not.toContain("DAG");
  });
});

describe("a DAG's line in the Recent rail", () => {
  const feed = [
    { key: "t", at: 2, time: "12:01", who: "TASK-1", what: "claimed", where: "Ready → In progress", task: "TASK-1" },
    { key: "d", at: 1, time: "12:00", who: "runs/pr-watch", what: "finished", where: "ok", tone: "ok" as const, dag: "runs/pr-watch" },
  ];
  const lines = () => [...host.querySelectorAll<HTMLElement>("#feed > div")];
  const hover = (el: HTMLElement) => act(() => void el.dispatchEvent(new MouseEvent("pointerover", { bubbles: true })));
  beforeEach(() => act(() => stores[0].set({ feed })));

  it("is inert on the Star Map, which draws no DAG", () => {
    expect(lines().map((l) => l.classList.contains("go"))).toEqual([true, false]);
  });

  it("lights the DAG's row in the DAGs view while hovered, and its click opens the DAG's modal", async () => {
    await open(dagsNode());
    const [task, dag] = lines();

    expect([task.classList.contains("go"), dag.classList.contains("go")]).toEqual([false, true]);
    hover(dag);
    expect([...host.querySelectorAll<HTMLElement>("#dg .drow.spot")].map((r) => r.dataset.dag)).toEqual(["runs/pr-watch"]);
    act(() => void dag.dispatchEvent(new MouseEvent("pointerout", { bubbles: true })));
    expect(q("#dg .drow.spot")).toBeNull();

    expect(q("#dg .dgm")).toBeNull();
    act(() => dag.click());
    expect(q('.dgm[role="dialog"]')!.getAttribute("aria-label")).toBe("runs/pr-watch");
  });
});
