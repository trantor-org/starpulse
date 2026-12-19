// @vitest-environment jsdom
// The Kanban page over its real feed and a faked server: the list and detail reads, then the Tasks stream places the cards.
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
import { READS } from "../templates/kanban/reads";
import { LIFECYCLE_ROLES } from "./lifecycleRoles";

const pull = { repo: "o/r", number: 5, state: "OPEN", isDraft: false, checksVerdict: "pending", checksSettled: true, conflictVerdict: "mergeable", threads: 0, url: "https://github.com/o/r/pull/5" };
const VERDICTS: Record<string, string> = { pass: "passed", failing: "failed", pending: "pending" };
const AT = Math.floor(Date.now() / 1000);
/** A Task in the Summary shape `GET /api/tasks` and the Tasks stream carry. */
const summary = (state: string, checks: string, entered: number, id = "PROJ-1", waits: (string | [string, number])[] = []) => ({
  id, title: "a card", state, previousLane: null, phase: null, substate: null, skill: null, assignee: "", milestone: "m-1", tier: "standard", type: "task",
  source: "", impact: "low", urgency: "low", model: null, effort: null, labels: [], created: 100, entered, workable: true, waitingForRoom: null,
  dependencies: waits.map((wait) => { const [key, criterion] = typeof wait === "string" ? [wait, null] : wait; return { kind: "TASK", task: { id: key, key }, criterion }; }),
  sessionActivity: null, awaiting: null, frozen: null, startCriteria: [], pauseReason: "", worked: null, rel: { pull_requests: [{ ...pull, checksVerdict: VERDICTS[checks] }] },
});
const HEALTH = { components: [{ name: "board", ready: true, detail: "" }], build: "b1", restarting: false, at: Date.now() / 1000 };
const record = (name: string, states: string[], more: object = {}) => ({
  name, type: "machine", states: states.map((id) => ({ id })), transitions: [], writers: [], launches: [], parents: [], children: [], ...more,
});
const page = (items: unknown[]) => ({ position: 7, items, next: null });
/** What the server answers each read of a board holding `cards` with, `done` finished today, its CI row passing for PROJ-1. */
const served = (cards: ReturnType<typeof summary>[], done: ReturnType<typeof summary>[] = []): Record<string, unknown> => ({
  "/api/board": { taskPrefix: "PROJ", roles: LIFECYCLE_ROLES, views: { kanban: { template: "kanban", machines: ["harness", "ci"], detail: "/api/tasks/{id}", list: { path: "/api/tasks", filters: { doneWithinDays: null } } } } },
  "/api/tasks?limit=250": page(cards),
  "/api/tasks?doneWithinDays=1&limit=250": page(done),
  "/api/machines/board": record("board", [...LIFECYCLE_ROLES.lanes!, "done"]),
  "/api/machines/harness": record("harness", ["running"]),
  "/api/machines/ci": record("ci", ["running", "passing"], { source: "GitHub" }),
  "/api/milestones?ids=m-1&limit=250": { items: [{ id: "01a2", key: "m-1", done: 3, total: cards.length + 3 }], total: 1 },
});
const ROWS = /^\/api\/(machines\/(harness|ci)|tasks\/PROJ-1)\/rows/;
const ciRow = { machine: "ci", id: "PROJ-1", title: "a card", model: "", task: "PROJ-1", state: "passing", steps: 1, active: AT - 60 };
/** The server: each read's answer, the ci machine's rows, the streams, and 404 for anything else. */
function server(reads: Record<string, unknown>) {
  const tasks = events(), health = events(), asked: string[] = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string) => {
    asked.push(url);
    const answer = (body: unknown) => ({ ok: true, status: 200, json: async () => body });
    if (url === "/api/tasks?from=7") return tasks.response;
    if (url === "/api/health") return health.response;
    if (url.startsWith("/api/machines/ci/rows?")) return answer({ position: 7, items: [ciRow] });
    if (url.startsWith("/api/machines/harness/rows?")) return answer({ position: 7, items: [] });
    if (url === "/api/tasks/PROJ-1/rows") return answer({ position: 7, items: [{ ...ciRow, trail: [{ state: "passing", event: "CI_PASSED", at: AT - 60 }] }] });
    return url in reads && !ROWS.test(url) ? answer(reads[url]) : { ok: false, status: 404, json: async () => ({}) };
  }));
  return { tasks, health, asked };
}
/** The path of the fetch list a request is one of. */
const listed = (url: string) => READS.some((read) => new RegExp(`^${read.replace(/\{\w+\}/g, "[^/]+")}$`).test(url.split("?")[0]));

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
  const start = () => {
    const hud = new HudStore(), moves = new MoveStore((async () => ({ ok: true })) as never);
    const starts = new StartStore((async () => ({})) as never, moves);
    root.unmount(); // it clears `host`, which the outline's slot then shares with the page
    const outline = host.appendChild(document.createElement("section"));
    root = createRoot(host.appendChild(document.createElement("div")));
    const Page = () => <Kanban hud={useSyncExternalStore(hud.subscribe, hud.get)} moves={moves} starts={starts} compact={false} starMap={() => {}} searchSlot={null} outlineSlot={outline} />;
    feed = boardFeed(hud, () => ADMIN_DEFAULTS, new BoardKeepStore().keeps);
    feed.start();
    root.render(<Page />);
    return hud;
  };
  const card = (lane: string, id = "PROJ-1") => host.querySelector(`#cols .col[data-lane="${lane}"] .card[data-id="${id}"]`);

  it("draws the cards, their status lines, the header counts and the outline from list and detail reads, and reads no View", async () => {
    const finished = summary("done", "pass", AT - 10, "PROJ-9");
    const { tasks, health, asked } = server(served([summary("ready", "pending", 200), finished], [finished]));
    const hud = start();
    health.send(HEALTH);
    await vi.waitFor(() => expect(card("ready")?.querySelector(".pr.pending")).toBeTruthy());
    await vi.waitFor(() => expect(card("ready")?.textContent).toContain("ci· running"));
    expect(card("ready")?.querySelector(".p.mapped")?.getAttribute("title")).toContain("mapped from GitHub");
    await vi.waitFor(() => expect(host.querySelector("header .count")?.textContent).toBe("1 open · 1 done"));
    await vi.waitFor(() => expect(host.querySelector(".ms")?.textContent).toBe("m-13/5"));
    await vi.waitFor(() => expect(hud.get().feed.map((line) => line.what)).toContain("ci_passed"));

    tasks.send({ position: 8, id: "PROJ-1", event: null, card: summary("in_progress", "pending", 300) });
    await vi.waitFor(() => expect(card("in_progress")).toBeTruthy());
    expect(card("ready")).toBeNull();
    tasks.send({ position: 9, id: "PROJ-1", event: null, card: summary("in_progress", "pass", 300) });
    await vi.waitFor(() => expect(card("in_progress")?.querySelector(".pr.pass")).toBeTruthy());

    expect(asked.filter((url) => url.startsWith("/api/views"))).toEqual([]);
    expect(asked.filter((url) => !listed(url))).toEqual([]);
  });

  it("draws each pull request's checks, conflict, threads and merged or closed on the card and in the drawer, with no empty check list", async () => {
    const at = (number: number, over: object) => ({ ...pull, number, url: `https://github.com/o/r/pull/${number}`, ...over });
    const pulls = [
      at(5, { checksVerdict: "passed" }),
      at(6, { checksVerdict: "failed", conflictVerdict: "conflicted", threads: 2 }),
      at(7, { state: "MERGED" }),
      at(8, { state: "CLOSED" }),
    ];
    const reads = served([{ ...summary("ready", "pass", 200), rel: { pull_requests: pulls } }]);
    // with no CI machine a drawer row draws the pull request's own state, not a CI trail's
    (reads["/api/board"] as { views: { kanban: { machines: string[] } } }).views.kanban.machines = ["harness"];
    const { health } = server(reads);
    start();
    health.send(HEALTH);
    await vi.waitFor(() => expect(card("ready")?.querySelectorAll(".pr")).toHaveLength(4));
    expect([...card("ready")!.querySelectorAll(".pr")].map((chip) => [chip.className, chip.getAttribute("title")])).toEqual([
      ["pr pass", "#5 checks pass"],
      ["pr fail conflict", "#6 checks failing, merge conflict, 2 open review threads"],
      ["pr merged", "#7 merged"],
      ["pr more closed", "#8 closed"],
    ]);

    act(() => (card("ready") as HTMLElement).click());
    await vi.waitFor(() => expect(document.querySelectorAll("#kbm .pull")).toHaveLength(4));
    expect([...document.querySelectorAll("#kbm .pull")].map((row) => row.textContent)).toEqual([
      "o/r#5 ↗checks pass",
      "o/r#6 ↗checks failing2 unread reviews",
      "o/r#7 ↗merged",
      "o/r#8 ↗closed",
    ]);
    // a row is its link, its state and its unread count: nothing that would hold a list of checks
    expect(document.querySelectorAll("#kbm .pull > :not(a, .chk, .rd)")).toHaveLength(0);
  });

  it("works out Waiting stacks and what each task holds from the listed dependencies, and again as a card moves", async () => {
    const blocker = summary("in_progress", "pending", 200), two = summary("waiting", "pending", 201, "PROJ-2", ["PROJ-1"]), three = summary("waiting", "pending", 202, "PROJ-3", ["PROJ-1", "PROJ-2"]);
    // a wait on one criterion of a task holds nothing
    const four = summary("waiting", "pending", 203, "PROJ-4", [["PROJ-1", 2]]);
    const { tasks, health } = server(served([blocker, two, three, four]));
    start();
    const holds = () => host.querySelector('.card[data-id="PROJ-1"] .holds')?.textContent;
    const stacks = () => host.querySelectorAll('#cols .col[data-lane="waiting"] .stack').length;
    health.send(HEALTH);
    await vi.waitFor(() => expect([holds(), stacks()]).toEqual(["⛓2", 1]));
    // the card still counts its criterion wait as an open dependency
    expect(host.querySelector('.card[data-id="PROJ-4"] .dep')?.textContent).toBe("⧗1");

    tasks.send({ position: 8, id: "PROJ-3", event: null, card: summary("ready", "pending", 300, "PROJ-3", ["PROJ-1", "PROJ-2"]) });
    await vi.waitFor(() => expect([holds(), stacks()]).toEqual(["⛓1", 0]));
  });
});
