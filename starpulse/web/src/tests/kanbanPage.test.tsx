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
const summary = (state: string, checks: string, entered: number, id = "PROJ-1", waits: string[] = []) => ({
  id, title: "a card", state, previousLane: null, phase: null, substate: null, skill: null, assignee: "", milestone: "m-1", tier: "standard", type: "task",
  source: "", impact: "low", urgency: "low", model: null, effort: null, labels: [], dependencies: waits.map((key) => ({ kind: "TASK", task: { id: key, key }, criterion: null })), created: 100, entered, workable: true, waitingForRoom: null,
  sessionActivity: null, awaiting: null, frozen: null, startCriteria: [], pauseReason: "", worked: null, rel: { pull_requests: [{ ...pull, checks }] },
});
/** The same Task as a View model Card: the drawn fields, an empty one left out. */
const stripped = (of: object) => Object.fromEntries(Object.entries(of).filter(([, value]) => value !== null && value !== "" && !(Array.isArray(value) && !value.length)));
const state = (id: string) => ({ id, name: id, initial: id === "ready", final: false, role: null, priority: 0 });
/** What the server derives from its Cards: none of it in a model whose test does not draw it. */
const NO_DERIVED = { stacks: [], holds: {}, holders: [], outline: [], options: { assignees: [], milestones: [], labels: [] }, cross: {} };
/** The View model of `cards`, each in its lane's one milestone stack, with the `derived` values the server built from them. */
const modelOf = (cards: ReturnType<typeof summary>[], derived: object = NO_DERIVED) => ({
  view: "kanban", template: "kanban", position: 7,
  model: {
    taskPrefix: "PROJ", roles: LIFECYCLE_ROLES, machines: [{ name: "board", states: LIFECYCLE_ROLES.lanes!.map(state), transitions: [], submachines: [], launches: {}, writers: {} }],
    columns: LIFECYCLE_ROLES.lanes!.map((id) => {
      const here = cards.filter((c) => c.state === id);
      return { state: id, label: id, count: here.length, stacks: here.length ? [{ milestone: "m-1", cards: here.map(stripped) }] : [] };
    }),
    off: [], settled: [], milestoneDone: [], archivedToday: 0, rows: [], ...derived,
  },
});
const MODEL = modelOf([summary("ready", "pending", 200)]);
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
      if (url === "/api/tasks?from=7&view=kanban") return tasks.response;
      if (url === "/graphql") return health.response;
      return { ok: false, status: 404, json: async () => ({}) };
    }));
    const hud = new HudStore(), moves = new MoveStore((async () => ({ ok: true })) as never);
    const starts = new StartStore((async () => ({})) as never, moves);
    const Page = () => <Kanban hud={useSyncExternalStore(hud.subscribe, hud.get)} moves={moves} starts={starts} compact={false} starMap={() => {}} searchSlot={null} outlineSlot={null} />;
    const drawn = (lane: string) => host.querySelector(`#cols .col[data-lane="${lane}"] .card[data-id="PROJ-1"]`);
    feed = boardFeed(hud, () => ADMIN_DEFAULTS, new BoardKeepStore().keeps);
    feed.start();
    root.render(<Page />);
    health.send({ data: { health: HEALTH } });
    await vi.waitFor(() => expect(drawn("ready")?.querySelector(".pr.pending")).toBeTruthy());
    await vi.waitFor(() => expect(asked).toContain("/api/tasks?from=7&view=kanban"));
    const read = [...asked];

    tasks.send({ position: 8, id: "PROJ-1", event: null, card: summary("in_progress", "pending", 300) });
    await vi.waitFor(() => expect(drawn("in_progress")).toBeTruthy());
    expect(drawn("ready")).toBeNull();
    tasks.send({ position: 9, id: "PROJ-1", event: null, card: summary("in_progress", "pass", 300) });
    await vi.waitFor(() => expect(drawn("in_progress")?.querySelector(".pr.pass")).toBeTruthy());

    expect(asked).toEqual(read);
    expect(read.filter((url) => url !== "/graphql")).toEqual(["/api/views/kanban/model", "/api/tasks?from=7&view=kanban"]);
  });

  it("redraws a stack and a hold count from the derived values a move sends, with no read after the first", async () => {
    const tasks = events(), health = events(), asked: string[] = [];
    const blocker = summary("in_progress", "pending", 200), two = summary("waiting", "pending", 201, "PROJ-2", ["PROJ-1"]), three = summary("waiting", "pending", 202, "PROJ-3", ["PROJ-1", "PROJ-2"]);
    const grouped = { ...NO_DERIVED, holds: { "PROJ-1": 2, "PROJ-2": 1 }, stacks: [{ top: "PROJ-2", members: ["PROJ-2", "PROJ-3"], links: { "PROJ-3": ["PROJ-2"] } }] };
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      asked.push(url);
      if (url === "/api/views/kanban/model") return { ok: true, status: 200, json: async () => modelOf([blocker, two, three], grouped) };
      if (url === "/api/tasks?from=7&view=kanban") return tasks.response;
      if (url === "/graphql") return health.response;
      return { ok: false, status: 404, json: async () => ({}) };
    }));
    const hud = new HudStore(), moves = new MoveStore((async () => ({ ok: true })) as never);
    const starts = new StartStore((async () => ({})) as never, moves);
    const Page = () => <Kanban hud={useSyncExternalStore(hud.subscribe, hud.get)} moves={moves} starts={starts} compact={false} starMap={() => {}} searchSlot={null} outlineSlot={null} />;
    const holds = () => host.querySelector('.card[data-id="PROJ-1"] .holds')?.textContent;
    const stacks = () => host.querySelectorAll('#cols .col[data-lane="waiting"] .stack').length;
    feed = boardFeed(hud, () => ADMIN_DEFAULTS, new BoardKeepStore().keeps);
    feed.start();
    root.render(<Page />);
    health.send({ data: { health: HEALTH } });
    await vi.waitFor(() => expect([holds(), stacks()]).toEqual(["⛓2", 1]));
    await vi.waitFor(() => expect(asked).toContain("/api/tasks?from=7&view=kanban"));
    const read = [...asked];

    tasks.send({ position: 8, id: "PROJ-3", event: null, card: summary("ready", "pending", 300, "PROJ-3", ["PROJ-1", "PROJ-2"]), derived: { ...NO_DERIVED, holds: { "PROJ-1": 1, "PROJ-2": 0 }, stacks: [] } });
    await vi.waitFor(() => expect([holds(), stacks()]).toEqual(["⛓1", 0]));

    expect(asked).toEqual(read);
  });
});
