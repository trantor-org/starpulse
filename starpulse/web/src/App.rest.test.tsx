// @vitest-environment jsdom
// The page on the Admin view over its real feed and a faked server: the Autopilot card and the health stream draw from the REST routes, and nothing asks /graphql.
// @ts-expect-error Vitest runs this test in Node; production source stays browser-only.
import { readFileSync } from "node:fs";
// @ts-expect-error Same Node-only import: jsdom swaps the global URL for one readFileSync refuses.
import { URL as NodeURL } from "node:url";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { BOARD_DRAWN } from "./shared/boardMark";
import { LIFECYCLE_ROLES } from "./tests/lifecycleRoles";

vi.mock("./api/reload", () => ({ reloadWhenIdle: vi.fn(() => () => {}) }));
vi.mock("./render/renderer", () => ({ renderer: () => ({ start: vi.fn(), stop: vi.fn(), show: vi.fn(), follow: vi.fn(), refresh: vi.fn() }) }));

const page = readFileSync(new NodeURL("../index.html", import.meta.url), "utf8");
const frames = page.slice(page.indexOf("<body>") + 6, page.indexOf('<script type="module"'));
const STATUS = { enabled: true, harness: "claude-code", sampledAt: null, dimensions: [{ name: "cpu", use: 41, limit: 80 }] };
const state = (id: string) => ({ id, name: id, initial: id === "ready", final: false, role: null, priority: 0 });
/** The Kanban's View model of an empty board, which the feed reads whatever view the page shows. */
const MODEL = {
  view: "kanban", template: "kanban", position: 7,
  model: {
    taskPrefix: "PROJ", roles: LIFECYCLE_ROLES, machines: [{ name: "board", states: LIFECYCLE_ROLES.lanes!.map(state), transitions: [], submachines: [], launches: {}, writers: {} }],
    columns: LIFECYCLE_ROLES.lanes!.map((id) => ({ state: id, label: id, count: 0, stacks: [] })),
    off: [], settled: [], milestoneDone: [], archivedToday: 0, rows: [], stacks: [], holds: {}, holders: [], outline: [], options: { assignees: [], milestones: [], labels: [] }, cross: {},
  },
};
const HEALTH = { components: [{ name: "board", ready: true, detail: "" }], build: "b1", restarting: false, at: Date.now() / 1000 };

/** An event stream the test sends `next` frames on. jsdom has no streams, so its body is the reader the page takes. */
function events() {
  const frames: Uint8Array[] = [], waiting: ((r: ReadableStreamReadResult<Uint8Array>) => void)[] = [];
  const read = () => new Promise<ReadableStreamReadResult<Uint8Array>>((r) => (frames.length ? r({ done: false, value: frames.shift()! }) : waiting.push(r)));
  const response = { ok: true, status: 200, json: async () => ({}), body: { getReader: () => ({ read, cancel: async () => {}, releaseLock: () => {} }) } } as unknown as Response;
  const send = (data: unknown) => {
    const value = new TextEncoder().encode(`event: next\ndata: ${JSON.stringify(data)}\n\n`);
    const reader = waiting.shift();
    if (reader) reader({ done: false, value });
    else frames.push(value);
  };
  return { response, send };
}

let root: Root;
beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  vi.resetModules();
  vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
  localStorage.clear();
  history.replaceState(null, "", "/?view=admin");
  document.body.innerHTML = frames;
  performance.mark(BOARD_DRAWN);
});
afterEach(() => {
  act(() => root.unmount());
  document.body.innerHTML = "";
  performance.clearMarks(BOARD_DRAWN);
  vi.unstubAllGlobals();
});

describe("the Admin page's scheduler and health", () => {
  it("draws the Autopilot card from /api/scheduler and follows /api/health, with no request to /graphql", async () => {
    const health = events(), scheduler = events(), tasks = events(), asked: string[] = [];
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      asked.push(String(url));
      if (url === "/api/health") return health.response;
      if (url === "/api/views/kanban/model") return Response.json(MODEL);
      if (url === "/api/tasks?from=7&view=kanban") return tasks.response;
      if (url === "/api/scheduler?from=1") return scheduler.response;
      if (url === "/api/scheduler") return new Response(JSON.stringify({ position: 1, status: STATUS }));
      return new Response("{}", { status: 503 });
    }));
    const { boot } = await import("./boot");
    const { App } = await import("./App");
    const { pageBuild } = await import("./api/pageBuild");
    boot(vi.fn());
    root = createRoot(document.getElementById("root")!);
    await act(async () => root.render(<App />));

    await vi.waitFor(() => expect(document.querySelector('[role="switch"][aria-label="Autopilot"]')?.getAttribute("aria-checked")).toBe("true"));
    await vi.waitFor(() => expect(asked).toContain("/api/scheduler?from=1"));
    health.send(HEALTH);
    health.send({ ...HEALTH, build: "b2" });
    await vi.waitFor(() => expect(pageBuild.outdated()).toBe(true));

    scheduler.send({ ...STATUS, enabled: false });
    await vi.waitFor(() => expect(document.querySelector('[role="switch"][aria-label="Autopilot"]')?.getAttribute("aria-checked")).toBe("false"));
    expect(asked.filter((url) => url.includes("graphql"))).toEqual([]);
  });
});
