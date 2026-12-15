// @vitest-environment jsdom
// The Kanban page over its real feed and a faked server: one View model read, then the Tasks stream places the cards.
import { act, useSyncExternalStore } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { MoveStore } from "../features/kanban/move";
import { StartStore } from "../features/kanban/start";
import { ADMIN_DEFAULTS } from "../features/admin/adminPrefs";
import { boardFeed, type BoardFeed } from "../render/boardFeed";
import { HudStore } from "../render/hud";
import { BoardKeepStore } from "../features/admin/boardKeep";
import { Kanban } from "../templates/kanban/Kanban";
import { LIFECYCLE_ROLES } from "./lifecycleRoles";

const pull = { repo: "o/r", number: 5, state: "OPEN", isDraft: false, mergeable: "MERGEABLE", checks: "pending", threads: 0, mergedAt: null, mergeSha: null };
/** A Task in the Summary shape the View model and the Tasks stream carry. */
const summary = (state: string, checks: string, entered: number) => ({
  id: "PROJ-1", title: "a card", state, previousLane: null, phase: null, substate: null, skill: null, assignee: "", milestone: "m-1", tier: "standard", type: "task",
  source: "", impact: "low", urgency: "low", model: null, effort: null, labels: [], dependencies: [], created: 100, entered, workable: true, waitingForRoom: null,
  sessionActivity: null, awaiting: null, frozen: null, startCriteria: [], pauseReason: "", worked: null, rel: { pull_requests: [{ ...pull, checks }] },
});
/** The same Task as a View model Card: the drawn fields, an empty one left out. */
const stripped = (of: object) => Object.fromEntries(Object.entries(of).filter(([, value]) => value !== null && value !== "" && !(Array.isArray(value) && !value.length)));
const state = (id: string) => ({ id, name: id, initial: id === "ready", final: false, role: null, priority: 0 });
const MODEL = {
  view: "kanban", template: "kanban", shaper: "group-by-state", position: 7,
  model: {
    taskPrefix: "PROJ", roles: LIFECYCLE_ROLES, machines: [{ name: "board", states: LIFECYCLE_ROLES.lanes!.map(state), transitions: [], submachines: [], launches: {}, writers: {} }],
    columns: LIFECYCLE_ROLES.lanes!.map((id) => ({ state: id, label: id, count: id === "ready" ? 1 : 0, stacks: id === "ready" ? [{ milestone: "m-1", cards: [stripped(summary("ready", "pending", 200))] }] : [] })),
    off: [], settled: [], milestoneDone: [], archivedToday: 0, rows: [],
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

let host: HTMLDivElement, root: Root, feed: BoardFeed;
beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = false; // the feed writes the HUD on its own timers
  localStorage.clear();
  history.replaceState(null, "", "/?view=kanban");
  vi.stubGlobal("IntersectionObserver", class { observe() {} unobserve() {} disconnect() {} });
  Element.prototype.scrollIntoView = () => {};
  host = document.body.appendChild(document.createElement("div"));
  root = createRoot(host);
});
afterEach(() => {
  feed.stop();
  act(() => root.unmount());
  host.remove();
  vi.unstubAllGlobals();
});

describe("the Kanban page", () => {
  it("moves a card and changes its checks as the Tasks stream says, with no request after its first View model read", async () => {
    const tasks = events(), health = events(), asked: string[] = [];
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      asked.push(url);
      if (url === "/api/views/kanban/model") return { ok: true, status: 200, json: async () => MODEL };
      if (url === "/api/tasks?from=7") return tasks.response;
      if (url === "/graphql") return health.response;
      return { ok: false, status: 404, json: async () => ({}) };
    }));
    const hud = new HudStore(), moves = new MoveStore((async () => ({ ok: true })) as never);
    const starts = new StartStore((async () => ({})) as never, moves);
    const Page = () => <Kanban hud={useSyncExternalStore(hud.subscribe, hud.get)} moves={moves} starts={starts} compact={false} constellation={() => {}} searchSlot={null} outlineSlot={null} />;
    const drawn = (lane: string) => host.querySelector(`#cols .col[data-lane="${lane}"] .card[data-id="PROJ-1"]`);
    feed = boardFeed(hud, () => ADMIN_DEFAULTS, new BoardKeepStore().keeps);
    feed.start();
    root.render(<Page />);
    health.send({ data: { health: HEALTH } });
    await vi.waitFor(() => expect(drawn("ready")?.querySelector(".pr.pending")).toBeTruthy());
    await vi.waitFor(() => expect(asked).toContain("/api/tasks?from=7"));
    const read = [...asked];

    tasks.send({ position: 8, id: "PROJ-1", event: null, card: summary("in_progress", "pending", 300) });
    await vi.waitFor(() => expect(drawn("in_progress")).toBeTruthy());
    expect(drawn("ready")).toBeNull();
    tasks.send({ position: 9, id: "PROJ-1", event: null, card: summary("in_progress", "pass", 300) });
    await vi.waitFor(() => expect(drawn("in_progress")?.querySelector(".pr.pass")).toBeTruthy());

    expect(asked).toEqual(read);
    expect(read.filter((url) => url !== "/graphql")).toEqual(["/api/views/kanban/model", "/api/tasks?from=7"]);
  });
});
