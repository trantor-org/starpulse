// @vitest-environment jsdom
// The Kanban page over its real feed and a faked server: the list and detail reads, then the Tasks stream places the cards.
// @ts-expect-error Vitest runs this test in Node; production source stays browser-only.
import { readFileSync } from "node:fs";
// @ts-expect-error as above
import { URL as NodeURL } from "node:url";
import { act, useSyncExternalStore } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { MoveStore } from "../features/kanban/move";
import { StartStore } from "../features/kanban/start";
import { AccountsCard } from "../features/admin/AccountsCard";
import { ADMIN_DEFAULTS } from "../features/admin/adminPrefs";
import { boardFeed, type BoardFeed } from "../render/boardFeed";
import { HudStore } from "../render/hud";
import { BoardKeepStore } from "../features/admin/boardKeep";
import { Kanban } from "../templates/kanban/Kanban";
import { READS } from "../templates/kanban/reads";
import { LIFECYCLE_ROLES } from "./lifecycleRoles";
import { v1Change, v1Relations, v1Session, v1Tasks } from "./v1Answers";
import { keepBootRead } from "../shared/bootRead";
import { detailOf, wholeOf } from "./taskViewFixtures";
import { said, spelled } from "./spelled";

const pull = {
  repo: "o/r",
  number: 5,
  state: "OPEN",
  isDraft: false,
  checksVerdict: "pending",
  checksSettled: true,
  conflictVerdict: "mergeable",
  threads: 0,
  url: "https://github.com/o/r/pull/5",
};
const VERDICTS: Record<string, string> = { pass: "passed", failing: "failed", pending: "pending" };
const AT = Math.floor(Date.now() / 1000);
/** A Task as the page holds a card. */
const summary = (
  state: string,
  checks: string,
  entered: number,
  id = "PROJ-1",
  waits: (string | [string, number])[] = [],
) => ({
  id,
  title: "a card",
  state,
  previousLane: null,
  phase: null,
  substate: null,
  skill: null,
  assignee: "",
  milestone: "m-1",
  tier: "standard",
  type: "task",
  source: "",
  impact: "low",
  urgency: "low",
  model: null,
  effort: null,
  labels: [],
  created: 100,
  entered,
  workable: true,
  waitingForRoom: null,
  dependencies: waits.map((wait) => {
    const [key, criterion] = typeof wait === "string" ? [wait, null] : wait;
    return { kind: "TASK", task: { id: key, key }, criterion };
  }),
  sessionActivity: null,
  awaiting: null,
  frozen: null,
  startCriteria: [],
  pauseReason: "",
  worked: null,
  stateTime: { seconds: 0, stays: 0 },
  rel: { pull_requests: [{ ...pull, checksVerdict: VERDICTS[checks] }] },
});
/** The fields a listed Task holds that another context owns, each saying what the Card must not draw. */
const ELSEWHERE = {
  phase: "review_fix",
  substate: "listed_step",
  skill: { name: "review-fix", states: ["listed_step"], current: "listed_step" },
  finishedDependencies: ["PROJ-2"],
  sessionActivity: { state: "working", last_turn_at: new Date().toISOString() },
  worked: { seconds: 999999, stays: 9 },
  waitingForRoom: true,
};
/** A held In Progress Task, listed saying one thing while its own reads say another. */
const held = () =>
  ({
    ...summary("in_progress", "pending", AT - 60),
    ...ELSEWHERE,
    assignee: "s-1",
    stateTime: { seconds: 7200, stays: 2 },
  }) as unknown as ReturnType<typeof summary>;
const session = (state: string, lastTurn: number) => ({
  session: "s-1",
  harness: "claude-code",
  task: { uuid: "01a3", key: "PROJ-1" },
  state,
  // the card's idle age is since the settle a hook told, not since the transcript's last turn
  lastTurnAt: new Date((lastTurn - 7200) * 1000).toISOString(),
  settledOn: new Date(lastTurn * 1000).toISOString(),
});
const phaseRow = (machine: string, state: string) => ({
  machine,
  key: "PROJ-1",
  taskId: "0190-uuid",
  state,
  steps: 1,
  activeOn: AT - 90,
});
/** The reads of a board whose working state runs the In Progress machine, whose build phase runs the build machine. */
const phased = (cards: ReturnType<typeof summary>[]) => ({
  ...served(cards),
  "/api/v1/machines/board": record("board", [...LIFECYCLE_ROLES.lanes!, "done"], {
    children: [{ machine: "in-progress", state: "in_progress" }],
  }),
  "/api/v1/machines/in-progress": record("in-progress", ["build", "deliver"], {
    children: [
      { machine: "build", state: "build", skill: "tdd" },
      { machine: "review-fix", state: "deliver" },
    ],
    parents: [{ machine: "board", state: "in_progress" }],
  }),
  "/api/v1/machines/review-fix": record("review-fix", ["start"], {
    children: [{ machine: "review-triage", state: "start" }],
  }),
  "/api/v1/machines/review-triage": record("review-triage", ["replies_posted"]),
  "/api/v1/machines/build": record("build", ["worktree_ready", "red_proven", "green"], {
    parents: [{ machine: "in-progress", state: "build", skill: "tdd" }],
  }),
  "/api/v1/sessions": { position: 7, items: [session("idle", AT - 600)] },
});
const HEALTH = {
  components: [{ name: "board", ready: true, detail: "" }],
  build: "b1",
  restarting: false,
  at: Date.now() / 1000,
};
const record = (name: string, states: string[], more: object = {}) => ({
  name,
  type: "machine",
  states: states.map((id) => ({ id })),
  transitions: [],
  writers: [],
  launches: [],
  parents: [],
  children: [],
  ...more,
});
const page = (items: unknown[]) => ({ position: 7, items, next: null });
/** What the server answers each read of a board holding `cards` with, `done` finished today, its CI row passing for PROJ-1. */
const served = (
  cards: ReturnType<typeof summary>[],
  done: ReturnType<typeof summary>[] = [],
): Record<string, unknown> => ({
  "/api/v1/board": {
    taskPrefix: "PROJ",
    roles: LIFECYCLE_ROLES,
    phaseMachine: null,
    views: {
      kanban: {
        template: "kanban",
        machines: ["harness", "ci"],
        detail: "/api/v1/tasks/{id}",
        list: { path: "/api/v1/tasks" },
      },
    },
  },
  "/api/v1/tasks?limit=250": page(cards),
  "/api/v1/tasks?completeTime=&limit=250": page(done),
  "/api/v1/machines/board": record("board", [...LIFECYCLE_ROLES.lanes!, "done"], { layout: { rests: ["done"] } }),
  "/api/v1/machines/harness": record("harness", ["running"]),
  "/api/v1/machines/ci": record("ci", ["running", "passing"], { source: "GitHub" }),
  "/api/v1/milestones?ids=m-1&limit=250": {
    items: [{ id: "01a2", key: "m-1", done: 3, total: cards.length + 3 }],
    total: 1,
  },
});
const ciRow = {
  machine: "ci",
  key: "PROJ-1",
  taskId: "0190-uuid",
  state: "passing",
  steps: 1,
  activeOn: AT - 60,
};
const phaseRows = [phaseRow("in-progress", "build"), phaseRow("build", "red_proven")];
/** What `/api/v1` answers a list read at `url` over the fixtures `reads` holds; undefined for any other URL. */
function v1Read(url: string, reads: Record<string, unknown>) {
  const [path, query = ""] = url.split("?");
  const held = (key: string) => (reads[key] as { items: { key?: string; id?: string }[] } | undefined)?.items ?? [];
  if (path === "/api/v1/taskRelations") {
    const every = [...held("/api/v1/tasks?limit=250"), ...held("/api/v1/tasks?completeTime=&limit=250")];
    return v1Relations(7, every);
  }
  if (path === "/api/v1/sessions")
    return { position: 7, sessions: held("/api/v1/sessions").map(v1Session), nextPageToken: "" };
  if (path === "/api/v1/tasks") {
    const filter = new URLSearchParams(query).get("filter");
    if (filter?.startsWith("completedOn")) {
      const day = v1Tasks(7, held("/api/v1/tasks?completeTime=&limit=250"));
      // from further back than a day, the list names what finished before the day's too
      const from = Date.parse(/"(.+)"/.exec(filter)![1]);
      if (from > Date.now() - 1.5 * 86_400_000) return day;
      return { ...day, tasks: [...day.tasks, ...v1Tasks(7, held("older")).tasks] };
    }
    const all = held("/api/v1/tasks?limit=250") as { state?: string }[];
    return v1Tasks(7, filter === "ended=false" ? all.filter((t) => t.state !== "done") : all);
  }
  if (path === "/api/v1/milestones") {
    const filter = new URLSearchParams(query).get("filter")!;
    const every = held("/api/v1/milestones?ids=m-1&limit=250") as { key: string; closedOn?: string }[];
    const kept = every.filter((m) => (filter === "closed=false" ? !m.closedOn : filter.includes(`"${m.key}"`)));
    const milestones = kept.map((m) => ({ ...m, id: m.key }));
    return { milestones, nextPageToken: "", totalSize: milestones.length };
  }
  return undefined;
}

/** The server: each read's answer, the machine and task rows, the streams, and 404 for anything else. */
function server(reads: Record<string, unknown>) {
  const health = events(),
    one = events(),
    asked: string[] = [];
  const tasks = { send: (task: object) => one.send({ task: v1Change(task) }) },
    sessions = { send: (session: object) => one.send({ session: v1Session(session) }) },
    accounts = { send: (account: object) => one.send({ account }) };
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => {
      asked.push(url);
      const answer = (body: unknown) => ({ ok: true, status: 200, json: async () => spelled(body) });
      if (url === "/api/v1/health") return health.response;
      if (/^\/api\/v1\/stream\?from=[67]&sessions=true&accounts=true$/.test(url)) return one.response;
      const v1 = reads[url] ?? v1Read(url, reads);
      if (v1) return answer(v1);
      // every definition `reads` holds, as the one list answers them
      if (url === "/api/v1/machines?view=FULL&pageSize=25")
        return answer({
          machines: Object.keys(reads).flatMap((path) =>
            /^\/api\/v1\/machines\/[\w-]+$/.test(path) ? [reads[path]] : [],
          ),
          nextPageToken: "",
        });
      // the status rows of a listed Done task, which no test here gives one
      if (/^\/api\/v1\/machines\/\w+\/rows\?pageSize=500&filter=taskId/.test(url))
        return answer({ position: 7, rows: [], nextPageToken: "" });
      // PROJ-4's phase machine is one no step of its leads to, so its row places no phase
      if (url === "/api/v1/machines/-/rows?pageSize=500&filter=open%3Dtrue")
        return answer({
          position: 7,
          rows: [ciRow, ...phaseRows, { ...phaseRow("review-triage", "replies_posted"), key: "PROJ-4" }],
          nextPageToken: "",
        });
      if (url === "/api/v1/tasks/PROJ-1/rows?pageSize=250")
        return answer({
          position: 7,
          rows: [{ ...ciRow, trail: [{ state: "passing", event: "CI_PASSED", occurredOn: AT - 60 }] }, ...phaseRows],
          nextPageToken: "",
        });
      return url in reads ? answer(reads[url]) : { ok: false, status: 404, json: async () => spelled({}) };
    }),
  );
  return { tasks, health, sessions, accounts, asked };
}
/** The path of the fetch list a request is one of. */
const listed = (url: string) =>
  READS.some((read) => new RegExp(`^${read.replace(/\{\w+\}/g, "[^/]+")}$`).test(url.split("?")[0]));

/** An event stream the test sends `next` frames on. jsdom has no streams, so its body is the reader the page takes. */
function events() {
  const frames: Uint8Array[] = [],
    waiting: ((r: ReadableStreamReadResult<Uint8Array>) => void)[] = [];
  const read = () =>
    new Promise<ReadableStreamReadResult<Uint8Array>>((r) =>
      frames.length ? r({ done: false, value: frames.shift()! }) : waiting.push(r),
    );
  const response = {
    ok: true,
    status: 200,
    json: async () => spelled({}),
    body: { getReader: () => ({ read, cancel: async () => {}, releaseLock: () => {} }) },
  } as unknown as Response;
  const send = (data: unknown) => {
    const value = new TextEncoder().encode(`event: next\ndata: ${JSON.stringify(spelled(data))}\n\n`);
    const reader = waiting.shift();
    if (reader) reader({ done: false, value });
    else frames.push(value);
  };
  return { response, send };
}

/** Waits for what the page draws. A busy host stretches a draw past `vi.waitFor`'s 1 s, so the timeout only guards a hang. */
const until = (assertion: () => unknown) => vi.waitFor(assertion, { timeout: 20_000 });

let host: HTMLDivElement, root: Root, feed: BoardFeed;
beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = false; // the feed writes the HUD on its own timers
  localStorage.clear();
  history.replaceState(null, "", "/?view=kanban");
  vi.stubGlobal(
    "IntersectionObserver",
    class {
      observe() {}
      unobserve() {}
      disconnect() {}
    },
  );
  Element.prototype.scrollIntoView = () => {};
  host = document.body.appendChild(document.createElement("div"));
  root = createRoot(host);
});
afterEach(() => {
  feed.stop();
  void keepBootRead(Promise.resolve(null));
  act(() => root.unmount());
  host.remove();
  vi.unstubAllGlobals();
});

describe("the Kanban page", () => {
  const start = (keeps = new BoardKeepStore()) => {
    const hud = new HudStore(),
      moves = new MoveStore((async () => ({ ok: true })) as never);
    const starts = new StartStore((async () => ({})) as never, moves);
    root.unmount(); // it clears `host`, which the outline's slot then shares with the page
    const outline = host.appendChild(document.createElement("section"));
    root = createRoot(host.appendChild(document.createElement("div")));
    const Page = () => (
      <Kanban
        hud={useSyncExternalStore(hud.subscribe, hud.get)}
        moves={moves}
        starts={starts}
        compact={false}
        starMap={() => {}}
        searchSlot={null}
        outlineSlot={outline}
      />
    );
    feed = boardFeed(hud, () => ADMIN_DEFAULTS, keeps.keeps);
    feed.start();
    root.render(<Page />);
    return hud;
  };
  const card = (lane: string, id = "PROJ-1") =>
    host.querySelector(`#cols .col[data-lane="${said(lane)}"] .card[data-id="${id}"]`);

  it("draws the cards, their status lines, the header counts and the outline from list and detail reads alone", async () => {
    // its milestone is closed and not archived, so the list of those not closed leaves it out
    const finished = { ...summary("done", "pass", AT - 10, "PROJ-9"), milestone: "m-2" };
    const reads = served([summary("ready", "pending", 200), finished], [finished]);
    const { items } = reads["/api/v1/milestones?ids=m-1&limit=250"] as { items: object[] };
    items.push({ id: "01a3", key: "m-2", done: 4, total: 4, closedOn: "2026-01-01T00:00:00Z" });
    const { tasks, health, asked } = server(reads);
    history.replaceState(null, "", "/?view=kanban&task=PROJ-9"); // the finished task's view, which names its milestone
    start();
    health.send(HEALTH);
    await until(() => expect(card("ready")?.querySelector(".pr.pending")).toBeTruthy());
    await until(() => expect(card("ready")?.textContent).toContain("ci· running"));
    expect(card("ready")?.querySelector(".p.mapped")?.getAttribute("title")).toContain("mapped from GitHub");
    await until(() => expect(host.querySelector("header .count")?.textContent).toBe("1 open · 1 done"));
    await until(() => expect(host.querySelector(".ms")?.textContent).toBe("m-13/5"));
    expect(host.querySelectorAll(".ms")).toHaveLength(1);
    expect(asked).toContain(`/api/v1/milestones?pageSize=250&filter=${encodeURIComponent('id = "m-1"')}`);
    await until(() => expect(document.querySelector("#kbm")?.textContent).toContain("milestonem-2"));
    // a card in Ready has no phase track, so its rows are not read
    expect(asked.filter((url) => url === "/api/v1/tasks/PROJ-1/rows")).toEqual([]);
    tasks.send({ position: 8, id: "PROJ-1", event: null, card: summary("in_progress", "pending", 300) });
    await until(() => expect(card("in_progress")).toBeTruthy());
    expect(card("ready")).toBeNull();
    tasks.send({ position: 9, id: "PROJ-1", event: null, card: summary("in_progress", "pass", 300) });
    await until(() => expect(card("in_progress")?.querySelector(".pr.pass")).toBeTruthy());
    tasks.send({ position: 10, id: "PROJ-1", event: null, card: summary("done", "pass", AT) });
    await until(() => expect(host.querySelector("header .count")?.textContent).toBe("0 open · 2 done"));
    expect(card("in_progress")).toBeNull();

    expect(asked.filter((url) => !listed(url))).toEqual([]);
  });

  it("greys a down account's held tasks and shows its strip as account events arrive, with no further read", async () => {
    const reads = {
      ...served([
        { ...summary("in_progress", "pending", 300), assignee: "s-1" },
        { ...summary("review", "pass", 200, "PROJ-2"), assignee: "s-2" },
        { ...summary("in_progress", "pending", 100, "PROJ-3"), assignee: "s-3" },
      ]),
      "/api/v1/sessions": {
        position: 7,
        items: [
          { ...session("settled", AT), account: "second" },
          { ...session("settled", AT), session: "s-2", task: { key: "PROJ-2" }, account: "second" },
          { ...session("settled", AT), session: "s-3", task: { key: "PROJ-3" }, account: "main" },
        ],
      },
    };
    const { health, accounts, asked } = server(reads);
    const second = { name: "second", harness: "claude-code", liveSessions: 2, state: "up" };
    const strips = () => [...host.querySelectorAll(".strip")].map((strip) => strip.textContent);
    const greyed = () => [...host.querySelectorAll("#cols .card.adown")].map((c) => c.getAttribute("data-id"));
    start();
    health.send(HEALTH);
    await until(() => expect(card("review", "PROJ-2")).toBeTruthy());
    accounts.send(second);
    accounts.send({ ...second, name: "main" });
    await until(() => expect(card("in_progress", "PROJ-1")).toBeTruthy());
    expect(strips()).toEqual([]);
    const before = asked.length;

    const since = "2026-01-02T14:31:00Z"; // 07:31 in Arizona
    accounts.send({ ...second, state: "down", downReason: "SSH connection refused", downSince: since });

    await until(() => expect(greyed()).toEqual(["PROJ-1", "PROJ-2"]));
    expect(strips()).toEqual([
      "Account second is down · SSH connection refused · since 07:31 · 2 TasksSwitch to another accountTry to reconnect",
    ]);

    accounts.send(second);

    await until(() => expect(greyed()).toEqual([]));
    expect(strips()).toEqual([]);
    expect(asked.slice(before)).toEqual([]);
  });

  it("changes an account's row in Admin as account events arrive, with no further read", async () => {
    const { health, accounts, asked } = server(served([summary("in_progress", "pending", 300)]));
    const hud = start();
    const Card = () => {
      const { accounts: listed, cards, roles } = useSyncExternalStore(hud.subscribe, hud.get);
      return <AccountsCard accounts={listed} tasks={cards} waiting={roles.waiting} clock="24" />;
    };
    const admin = createRoot(host.appendChild(document.createElement("div")));
    admin.render(<Card />);
    const rows = () => [...host.querySelectorAll("#accounts .acct")].map((row) => [row.className, row.textContent]);
    const main = { name: "main", harness: "claude-code", liveSessions: 1, state: "up" };
    health.send(HEALTH);
    await until(() => expect(card("in_progress")).toBeTruthy());
    accounts.send(main);
    const up = [["row acct", "mainclaude-code1 session"]];
    await until(() => expect(rows()).toEqual(up));
    const before = asked.length;

    accounts.send({ ...main, state: "down", downReason: "no socket", downSince: "2026-01-02T14:31:00Z" });
    const down = "mainclaude-code1 sessionDown since 07:31 · no socketTry to reconnect";
    await until(() => expect(rows()).toEqual([["row acct down", down]]));
    accounts.send(main);
    await until(() => expect(rows()).toEqual(up));

    expect(asked.slice(before)).toEqual([]);
    admin.unmount();
  });

  it("takes no links from the task list, waits on at most three reads, and draws a task that changed between two answers", async () => {
    // PROJ-1 took its second wait at 7: the relations were read before it, at 6, and the task list after it
    const cards = [
      summary("ready", "pending", 200, "PROJ-1", ["PROJ-2", "PROJ-3"]),
      summary("ready", "pending", 200, "PROJ-2"),
      summary("in_progress", "pending", 300, "PROJ-3"),
    ];
    const RELATIONS = "/api/v1/taskRelations?pageSize=1000&filter=done%3Dfalse";
    const one = v1Relations(6, [summary("ready", "pending", 200, "PROJ-1", ["PROJ-2"])]);
    const { tasks, health, asked } = server({ ...served(cards), [RELATIONS]: one });
    let waiting = 0,
      most = 0;
    const answered = fetch as (url: string, init?: RequestInit) => Promise<Response>;
    const slowed = async (url: string, init?: RequestInit) => {
      if (new Headers(init?.headers).get("accept") === "text/event-stream") return answered(url, init);
      most = Math.max(most, ++waiting);
      await new Promise((go) => setTimeout(go, 2));
      waiting--;
      return answered(url, init);
    };
    vi.stubGlobal("fetch", slowed);
    // the page as it loads: index.html's head sends the first reads ahead of the bundle
    const head = /<script>([\s\S]*?)<\/script>/.exec(
      readFileSync(new NodeURL("../../index.html", import.meta.url), "utf8"),
    )![1];
    const win: { __earlyRead?: unknown } & Record<string, unknown> = {
      location: { search: "?view=kanban", pathname: "/", hash: "" },
      __boot: { prefs: { opensOn: "kanban" } },
      addEventListener: () => {},
    };
    new Function("window", "fetch", head)(win, slowed);
    vi.stubGlobal("__earlyRead", win.__earlyRead);
    start();
    health.send(HEALTH);
    const waits = () => card("ready")?.querySelector('[title*="open depend"]')?.getAttribute("title");
    await until(() => expect(waits()).toBe("1 open dependency"));
    await until(() => expect(asked).toContain("/api/v1/stream?from=6&sessions=true&accounts=true"));
    tasks.send({ position: 7, id: "PROJ-1", event: null, card: cards[0] });
    await until(() => expect(waits()).toBe("2 open dependencies"));

    expect(host.querySelectorAll(".card")).toHaveLength(3);
    expect(asked.filter((url) => url.startsWith("/api/v1/tasks?") && url.includes("ended"))).toHaveLength(1);
    expect(most).toBe(3);
  });

  it("offers Archive… on a task that has not ended and not on one in a state the board's machine rests in", async () => {
    const finished = summary("done", "pass", AT - 10, "PROJ-9");
    const { health } = server(served([summary("ready", "pending", 200)], [finished]));
    history.replaceState(null, "", "/?view=kanban&task=PROJ-9");
    start();
    health.send(HEALTH);
    const menu = () => [...document.querySelectorAll("#kbm .moremenu [role=menuitem]")].map((row) => row.textContent);
    await until(() => expect(menu()).toEqual(["Hide task", "Freeze…"]));
    await until(() => expect(card("ready")).toBeTruthy());

    act(() => (card("ready") as HTMLElement).click());
    await until(() => expect(menu()).toEqual(["Hide task", "Freeze…", "Archive…"]));
  });

  it("counts a Done task older than a day while the Done cards are kept longer", async () => {
    const settings = { board: { starmap: { keep: "hours", hours: 72 }, kanban: { keep: "hours", hours: 72 } } };
    void keepBootRead(Promise.resolve(settings));
    const keeps = new BoardKeepStore();
    keeps.adopt(settings);
    const older = summary("done", "pass", AT - 48 * 3600, "PROJ-8");
    const { health } = server({ ...served([summary("ready", "pending", 200)]), older: page([older]) });
    start(keeps);
    health.send(HEALTH);
    await until(() => expect(host.querySelector("header .count")?.textContent).toBe("1 open · 1 done"));
  });

  it("draws each pull request's checks, conflict, threads and merged or closed on the card and in the drawer, with no empty check list", async () => {
    const at = (number: number, over: object) => ({
      ...pull,
      number,
      url: `https://github.com/o/r/pull/${number}`,
      ...over,
    });
    const pulls = [
      at(5, { checksVerdict: "passed" }),
      at(6, { checksVerdict: "failed", conflictVerdict: "conflicted", threads: 2 }),
      at(7, { state: "MERGED" }),
      at(8, { state: "CLOSED" }),
    ];
    const reads = served([{ ...summary("ready", "pass", 200), rel: { pull_requests: pulls } }]);
    // with no CI machine a drawer row draws the pull request's own state, not a CI trail's
    (reads["/api/v1/board"] as { views: { kanban: { machines: string[] } } }).views.kanban.machines = ["harness"];
    const { health } = server(reads);
    start();
    health.send(HEALTH);
    await until(() => expect(card("ready")?.querySelectorAll(".pr")).toHaveLength(4));
    expect(
      [...card("ready")!.querySelectorAll(".pr")].map((chip) => [chip.className, chip.getAttribute("title")]),
    ).toEqual([
      ["pr pass", "#5 checks pass"],
      ["pr fail conflict", "#6 checks failing, merge conflict, 2 open review threads"],
      ["pr merged", "#7 merged"],
      ["pr more closed", "#8 closed"],
    ]);

    act(() => (card("ready") as HTMLElement).click());
    await until(() => expect(document.querySelectorAll("#kbm .pull")).toHaveLength(4));
    expect([...document.querySelectorAll("#kbm .pull")].map((row) => row.textContent)).toEqual([
      "o/r#5 ↗checks pass",
      "o/r#6 ↗conflicting2 unread reviews",
      "o/r#7 ↗merged",
      "o/r#8 ↗closed",
    ]);
    // a row is its link, its state and its unread count: nothing that would hold a list of checks
    expect(document.querySelectorAll("#kbm .pull > :not(a, .chk, .rd)")).toHaveLength(0);
  });

  it("works out Waiting stacks and what each task holds from the listed dependencies, and again as a card moves", async () => {
    const blocker = summary("in_progress", "pending", 200),
      two = summary("waiting", "pending", 201, "PROJ-2", ["PROJ-1"]),
      three = summary("waiting", "pending", 202, "PROJ-3", ["PROJ-1", "PROJ-2"]);
    // a wait on one criterion of a task holds nothing
    const four = summary("waiting", "pending", 203, "PROJ-4", [["PROJ-1", 2]]);
    const { tasks, health } = server(served([blocker, two, three, four]));
    start();
    const holds = () => host.querySelector('.card[data-id="PROJ-1"] .holds')?.textContent;
    const stacks = () => host.querySelectorAll(`#cols .col[data-lane="${said("waiting")}"] .stack`).length;
    health.send(HEALTH);
    await until(() => expect([holds(), stacks()]).toEqual(["⛓2", 1]));
    // the card still counts its criterion wait as an open dependency
    expect(host.querySelector('.card[data-id="PROJ-4"] .dep')?.textContent).toBe("⧗1");

    tasks.send({
      position: 8,
      id: "PROJ-3",
      event: null,
      card: summary("ready", "pending", 300, "PROJ-3", ["PROJ-1", "PROJ-2"]),
    });
    await until(() => expect([holds(), stacks()]).toEqual(["⛓1", 0]));
  });

  it("draws a Card's phase, session, total and waits from their own reads, never from the listed Task", async () => {
    const blocker = summary("ready", "pending", 201, "PROJ-2");
    // no phase row and no session is read for PROJ-4, so whatever it lists of either stays undrawn
    const bare = { ...held(), id: "PROJ-4" };
    const { health, sessions } = server(
      phased([
        { ...held(), dependencies: summary("ready", "pending", 1, "PROJ-1", ["PROJ-2"]).dependencies },
        blocker,
        bare,
      ]),
    );
    start();
    health.send(HEALTH);
    const drawn = () => card("in_progress");

    await until(() => expect(drawn()?.querySelector(".ph .chain")?.textContent).toBe("build· tdd"));
    expect(drawn()?.querySelector(".who.sess")?.textContent).toBe("session idle 10m");
    expect(drawn()?.querySelector(".worked")?.textContent).toBe("2h 1m");
    expect(drawn()?.textContent).not.toContain("waiting for room");
    expect(drawn()?.querySelector(".dep")?.textContent).toBe("⧗1");
    expect(card("in_progress", "PROJ-4")?.querySelector(".ph")).toBeNull();
    expect(card("in_progress", "PROJ-4")?.textContent).not.toContain("replies posted");
    expect(card("in_progress", "PROJ-4")?.querySelector(".who.sess")?.textContent).toBe("session unknown");

    sessions.send(session("working", AT));
    await until(() => expect(drawn()?.querySelector(".who.sess")).toBeNull());
    sessions.send(session("ended", AT));
    await until(() => expect(drawn()?.querySelector(".who.sess")?.textContent).toBe("session unknown"));
  });

  it("draws a working Task that made no phase move in the first phase of its kind's path", async () => {
    const fresh = { ...summary("in_progress", "pending", AT - 60, "PROJ-2"), kind: "execute" };
    const path = { key: "execute", label: "execute", retired: false, path: ["start", "build", "deliver"] };
    const { health } = server({ ...phased([fresh]), "/api/v1/taskKinds": { taskKinds: [path], version: 1 } });
    start();
    health.send(HEALTH);

    await until(() =>
      expect(card("in_progress", "PROJ-2")?.querySelector(".ph .chain")?.textContent).toBe("build· tdd"),
    );
  });

  it("judges a working Task's time by the budget its kind answers for its size", async () => {
    const working = (id: string, size: number) => ({
      ...summary("in_progress", "pending", AT - 60, id),
      stateTime: { seconds: 1500, stays: 1 },
      kind: "execute",
      size,
    });
    const kind = {
      key: "execute",
      label: "Execute",
      retired: false,
      path: ["start"],
      timeBudgets: { 3: 1200, 5: 3600 },
    };
    const cards = [working("PROJ-1", 3), working("PROJ-2", 5), working("PROJ-3", 8)];
    const { health } = server({ ...phased(cards), "/api/v1/taskKinds": { taskKinds: [kind], version: 1 } });
    start();
    health.send(HEALTH);

    const time = (id: string) => {
      const drawn = card("in_progress", id)?.querySelector(".worked");
      return [drawn?.className, drawn?.getAttribute("title")];
    };
    const told = "In Progress 26m in total over 2 stays";
    await until(() => expect(time("PROJ-1")).toEqual(["worked warm", `${told}, budget 20m`]));
    expect(time("PROJ-2")).toEqual(["worked", `${told}, budget 1h 0m`]);
    expect(time("PROJ-3")).toEqual(["worked warm", told]);
  });

  it("reads a Task's phase rows as it enters the working lane, and takes nothing the change says for another context", async () => {
    const { tasks, health } = server(phased([summary("ready", "pending", 200)]));
    start();
    health.send(HEALTH);
    await until(() => expect(card("ready")?.textContent).toContain("ci· running"));

    tasks.send({ position: 8, id: "PROJ-1", event: null, card: held() });

    await until(() => expect(card("in_progress")?.querySelector(".ph .chain")?.textContent).toBe("build· tdd"));
    expect(card("in_progress")?.querySelector(".worked")?.textContent).toBe("2h 1m");
    expect(card("in_progress")?.querySelector(".who.sess")?.textContent).toBe("session idle 10m");
    expect(card("in_progress")?.textContent).not.toContain("waiting for room");
  });
});

describe("an open task page", () => {
  const RECORD = "/api/v1/tasks/PROJ-1/record";
  const merged = (checked: boolean) =>
    wholeOf(
      detailOf({
        status: "review",
        description: "as filed",
        acceptanceCriteria: [{ n: 1, text: "The pull request is merged", checked }],
      }),
    );
  const inReview = (updatedAt: number) => ({ ...summary("review", "pass", 200), updatedAt });
  const box = () => document.querySelector<HTMLInputElement>("#kbm #ac1 input");

  /** The page with PROJ-1's task page open in Review, its merge criterion unticked. */
  const opened = async () => {
    const reads = { ...served([inReview(300)]), [RECORD]: merged(false) };
    const { tasks, health, asked } = server(reads);
    const hud = new HudStore(),
      moves = new MoveStore((async () => ({ ok: true })) as never);
    const starts = new StartStore((async () => ({})) as never, moves);
    const Page = () => (
      <Kanban
        hud={useSyncExternalStore(hud.subscribe, hud.get)}
        moves={moves}
        starts={starts}
        compact={false}
        starMap={() => {}}
        searchSlot={null}
        outlineSlot={null}
      />
    );
    feed = boardFeed(hud, () => ADMIN_DEFAULTS, new BoardKeepStore().keeps);
    feed.start();
    root.render(<Page />);
    health.send(HEALTH);
    const card = () => host.querySelector<HTMLElement>('#cols .card[data-id="PROJ-1"]');
    await until(() => expect(card()).toBeTruthy());
    act(() => card()!.click());
    await until(() => expect(box()?.checked).toBe(false));
    /** The board ticks the criterion: the task keeps its lane, and only its last write moves. */
    const tick = () => {
      reads[RECORD] = merged(true);
      tasks.send({ position: 8, id: "PROJ-1", event: null, card: inReview(400) });
    };
    return { tick, asked };
  };

  it("ticks the merge criterion after the merge while the task stays in Review", async () => {
    const { tick } = await opened();

    tick();

    await until(() => expect(box()?.checked).toBe(true));
  });

  it("keeps an unsaved edit while the board ticks a criterion, and shows the tick once the edit ends", async () => {
    const { tick, asked } = await opened();
    const editor = () => document.querySelector<HTMLTextAreaElement>('#kbm textarea[aria-label="Description"]');
    act(() => document.querySelector<HTMLButtonElement>('#kbm button.pen[aria-label="Edit description"]')!.click());
    const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value")!.set!;
    act(() => {
      setter.call(editor(), "a draft nobody saved");
      editor()!.dispatchEvent(new Event("input", { bubbles: true }));
    });

    tick();

    await until(() => expect(asked.filter((url) => url === RECORD)).toHaveLength(2));
    // the read is sent, not yet drawn: a task turn lets its answer land
    await new Promise((landed) => setTimeout(landed));
    expect(editor()!.value).toBe("a draft nobody saved");
    act(() =>
      [...document.querySelectorAll<HTMLButtonElement>("#kbm .sec.on button")]
        .find((b) => b.textContent === "Cancel")!
        .click(),
    );
    await until(() => expect(box()?.checked).toBe(true));
  });
});
