// @vitest-environment jsdom
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "../App";
import { BOARD_DRAWN } from "./boardDrawn";
import type { DagData } from "../features/dags/dagsModel";
import { jobsData } from "../tests/jobsFixtures";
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

const dagData: DagData = jobsData({
  now: 100,
  dags: [
    {
      id: "row",
      name: "runs/pr-watch",
      status: "SUCCEEDED",
      runId: "",
      startedOn: "",
      finishedOn: "1970-01-01T00:01:00Z",
      schedule: [],
      rerun: null,
      startUrl: "",
      steps: [{ name: "scan", depends: [], status: "SUCCEEDED", kind: null, precondition: null, lock: null, last: [] }],
      pool: "runs/main",
    },
    {
      id: "row",
      name: "runs/sweep",
      status: "NOT_STARTED",
      runId: "",
      startedOn: "",
      finishedOn: "",
      schedule: [],
      rerun: null,
      startUrl: "",
      steps: [
        { name: "scan", depends: [], status: "NOT_STARTED", kind: null, precondition: null, lock: null, last: [] },
      ],
    },
  ],
  domains: [{ name: "Board", dags: [{ name: "runs/pr-watch" }, { name: "runs/sweep" }] }],
  pools: [{ name: "runs/main", cap: 2, running: 1, queued: 0 }],
  cues: [],
  flows: [],
});

let host: HTMLDivElement, root: Root;
const q = (sel: string) => host.querySelector<HTMLElement>(sel);
const views = () => [...host.querySelectorAll<HTMLElement>("#nav section.views:not(.admin-sec) .node")];
const dagsNode = () => views().find((n) => n.title === "Jobs")!;
/** Passes the reveal frames after a switch, when the page's own render catches up with the view already shown. */
const settle = () =>
  act(async () => {
    for (let i = 0; i < 10; i++) await new Promise((r) => requestAnimationFrame(r));
  });
/** Clicks a view's entry and lets the page catch up. */
const open = async (node: HTMLElement) => {
  await act(async () => node.click());
  await settle();
};

beforeEach(async () => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) =>
      url === "/api/v1/health" ? new Promise<Response>(() => {}) : new Response("{}", { status: 200 }),
    ),
  );
  localStorage.clear();
  stores.length = 0;
  history.replaceState(null, "", "/?view=star-map");
  host = document.body.appendChild(document.createElement("div"));
  // the views load on demand: have this one loaded, so a mount that opens it draws it at once
  await import("../features/dags/Dags");
  await (await import("../render/hudViews")).loadHudViews();
  root = createRoot(host);
  performance.mark(BOARD_DRAWN); // a page past its first frame: the navigator is filled
  await act(async () => root.render(<App />));
  act(() =>
    stores[0].set({ dags: dagData.model.rows.map((r) => r.name), dagData, jobsRead: true, pools: dagData.model.pools }),
  );
});
afterEach(() => {
  act(() => root.unmount());
  host.remove();
  document.body.className = "";
  performance.clearMarks(BOARD_DRAWN);
  vi.unstubAllGlobals();
});

describe("the navigator's DAGs entry", () => {
  it("lists DAGs under Views, after Kanban, with the star map glyph and the DAG count", () => {
    expect(views().at(-1)!.title).toBe("Jobs");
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
    expect(location.search).toBe("?view=star-map");

    await settle();
    expect(dagsNode().className).toContain("on here");
    expect(location.search).toBe("?view=jobs");
  });
});

describe("the DAGs view's navigator", () => {
  beforeEach(() => open(dagsNode()));

  it("shows the DAG filter and the Queues card, and not the Star Map's layers, DAG domains or search", () => {
    expect(q("#queues")!.textContent).toContain("main");
    expect([...host.querySelectorAll("#nav section.card h3")].map((h) => h.textContent)).toEqual(["Queues"]);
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
    const type = (v: string) =>
      act(() => {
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

  it("draws no legend", () => {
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
