import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { GRACE_MS, LOST_MS, QUIET_MS, RETRY_CAP_MS } from "./retry";
import { READ_TIMEOUT_MS } from "./jobReads";
import { openStream } from "./pageStream";
import type { Snapshot } from ".";
import { build } from "../render/scene";
import { merge, Moves } from "../render/sky";
import { laidOut } from "../tests/sceneFixtures";
import { jobsData } from "../tests/jobsFixtures";
import { keepBootRead } from "../shared/bootRead";
import { v1Change, v1History, v1Milestones, v1Relations, v1Session, v1Tasks } from "../tests/v1Answers";

// @ts-expect-error Vitest runs this test in Node; production source stays browser-only.
import { readFileSync } from "node:fs";
import { said, spelled } from "../tests/spelled";
import { lower } from "../shared/upper";

const page = readFileSync(new URL("../../index.html", import.meta.url), "utf8");

const state = (id: string, initial = false, final = false) => ({
  id,
  name: id,
  initial,
  final,
  role: null,
  priority: 0,
});
const MACHINE = {
  name: "board",
  states: [state("ready", true), state("done", false, true)],
  transitions: [],
  submachines: [],
  launches: {},
  writers: {},
};
const task = (id: string, state: string) => ({
  id,
  title: id,
  state,
  model: "p",
  impact: "low",
  urgency: "low",
  tier: "standard",
  source: "",
  assignee: null,
  labels: [],
  milestone: null as { key: string } | null,
  type: "task",
  dependencies: [] as {
    kind: "TASK" | "INCIDENT";
    source: string | null;
    task: { key: string } | null;
    criterion: number | null;
  }[],
  workable: true,
  created: 100,
  entered: 200,
  pauseReason: "",
  prs: [],
  previousLane: null,
  criteria: [],
  skill: null,
  phase: null,
  substate: null,
  planRevisions: 0,
});
const READ = {
  tasks: {
    position: 7,
    items: [task("TASK-1", "ready")],
    settled: [],
    milestoneDone: [],
    archived: [] as { id: string; archiveTime: number; model?: string }[],
    machineTasks: [],
  },
  board: {
    taskPrefix: "TASK",
    columns: MACHINE.states,
    roles: { initial: "ready", final: "done", startable: [], lanes: ["ready"] },
    machines: [MACHINE],
    error: null,
  },
};
const JOBS_READ = "/api/v1/jobs?pageSize=250";
/** The list of the tasks that have not ended. */
const OPEN_LIST = "/api/v1/tasks?pageSize=250&filter=ended%3Dfalse";
/** The read of the open tasks' rows on every machine. */
const OPEN = "/api/v1/machines/-/history?pageSize=500&filter=open%3Dtrue%20AND%20latest%3Dtrue";
/** The In Progress level of `PHASED`, worked out from its machines, its cards and TASK-1's rows. */
const LEVEL = {
  layout: [{ name: "in-progress", edges: [] }],
  lenses: ["ux", "code", "done"].map((lens) => said(lens)),
  tasks: [
    {
      id: "TASK-1",
      phase: said("qa"),
      lenses: { [said("ux")]: "queued", [said("code")]: "queued", [said("done")]: "queued" },
    },
    { id: "TASK-2", phase: said("build"), lenses: null },
  ],
};
const JOBS = { position: 3, jobs: [], nextPageToken: "", totalSize: 0, error: null, domains: [], cues: [], pools: [] };
/** A task's row on the build machine with a trail longer than the five steps a streamed row keeps. */
const ROWS = [
  {
    machine: "build",
    id: "TASK-1",
    task: "TASK-1",
    title: "TASK-1",
    model: "",
    state: "s6",
    steps: 7,
    active: 106,
    trail: Array.from({ length: 7 }, (_, i) => ({ state: `s${i}`, event: `E${i}`, at: 100 + i })),
  },
];
/** The read of everything a task did on `machine`, which a hover or the In Progress level asks. */
const traceOf = (machine: string, id = "TASK-1") =>
  `/api/v1/machines/${machine}/history?pageSize=500&filter=taskId%3D${id}`;
/** The In Progress level's read of TASK-1's lens rounds. */
const TRACE = traceOf("qa");
const LANE_ROW = {
  machine: "board",
  id: "TASK-1",
  task: "TASK-1",
  title: "TASK-1",
  model: "",
  state: "ready",
  steps: 1,
  active: 100,
  trail: [{ state: "ready", event: "to_ready", at: 100 }],
};
/** A board whose rows a build machine holds. */
const BUILT = { ...READ, board: { ...READ.board, machines: [MACHINE, { ...MACHINE, name: "build" }] } };
/** A machine with what its record adds to a list's: the fields are read by the Star Map alone. */
const recorded = (name: string, ids: string[], record: object) => ({
  ...MACHINE,
  name,
  states: ids.map((id, i) => state(id, i === 0)),
  record,
});
/** READ with the role that says which State a finished Task settles in. */
const FINISHING = { ...READ, board: { ...READ.board, roles: { ...READ.board.roles, done: "done" } } };
/** A Board whose Archived State is apart from Done. */
const ARCHIVING = {
  ...FINISHING,
  board: {
    ...FINISHING.board,
    roles: { ...FINISHING.board.roles, final: "archived" },
    machines: [{ ...MACHINE, states: [...MACHINE.states, state("archived", false, true)] }],
  },
};
/** The steps of `PHASED`'s qa machine, as its read lays them out. */
const STEPS = [{ name: "qa" }];
const PHASED = {
  ...READ,
  tasks: {
    ...READ.tasks,
    items: [task("TASK-1", "in_progress"), task("TASK-2", "in_progress")] as ReturnType<typeof task>[],
    machineTasks: [
      {
        machine: "in-progress",
        id: "TASK-1",
        task: "TASK-1",
        title: "TASK-1",
        model: "",
        state: "qa",
        steps: 1,
        active: 1,
        trail: [],
      },
    ] as never,
  },
  board: {
    ...READ.board,
    roles: { ...READ.board.roles, working: "in_progress" },
    machines: [
      { ...MACHINE, record: { children: [{ machine: "in-progress", state: "in_progress" }] } },
      recorded("in-progress", ["build", "qa"], {
        drawing: { levels: [{ name: "in-progress", edges: [] }], steps: [] },
        children: [{ machine: "qa", state: "qa" }],
      }),
      recorded("qa", ["ux", "code", "done"], {
        starMap: { round: "ROUND_STARTED", starts: {}, labels: {} },
        drawing: { steps: STEPS },
      }),
    ],
  },
};
const HEALTH = { components: [{ name: "board", ready: true, detail: "" }], build: "b1", restarting: false, at: 1000 };

const PING_MS = 15_000; // the server's `_PING_S`: every subscription sends a byte at least this often
const PING = new TextEncoder().encode(": ping\n\n");

/** The GraphQL fake's task in the Summary shape the list reads and the Tasks stream carry. */
const summary = ({ milestone, prs, ...t }: ReturnType<typeof task>) => ({
  ...t,
  milestone: milestone?.key ?? null,
  rel: { pull_requests: prs },
});

const milestoneOf = (t: { milestone?: { key: string } | string | null }) =>
  typeof t.milestone === "string" ? t.milestone : t.milestone?.key;

/** What a list or detail read at `url` answers over the same tasks; undefined for any other URL. */
function listed(url: string, { tasks, board }: typeof READ): Response | undefined {
  const [path, query = ""] = url.split("?");
  if (path === "/api/v1/board")
    return Response.json(
      spelled({ taskPrefix: board.taskPrefix, roles: board.roles, phaseMachine: "in-progress", views: {} }),
    );
  const { done: doneState, final: finalState } = board.roles as { done?: string; final?: string };
  const ended = (t: { state: string }) => t.state === doneState || t.state === finalState;
  // the listed Done Tasks, which no one archived, and the settled ones, which left the board
  const finished = () => [
    ...tasks.items.filter((t) => t.state === doneState).map((t) => ({ ...summary(t), completeTime: t.entered })),
    ...(tasks.settled as { id: string; at: number }[]).map(({ at, ...done }) => ({
      ...summary({ ...task(done.id, "done"), ...done, entered: at }),
      updatedAt: at,
      completeTime: at,
      archiveTime: at,
    })),
  ];
  // as the server answers `archivedOn`: the Archived Tasks and every Done one that left the board
  const archived = () =>
    [
      ...tasks.archived.map((t) => ({ ...task(t.id, board.roles.final), ...t })),
      ...(tasks.settled as { id: string }[]).map((done) => ({
        ...task(done.id, "done"),
        archiveTime: Date.now() / 1000,
      })),
    ].map((t) => ({ ...summary(t), archiveTime: t.archiveTime }));
  if (path === "/api/v1/taskRelations")
    return Response.json(spelled(v1Relations(tasks.position, tasks.items.map(summary))));
  if (path === "/api/v1/tasks") {
    const filter = new URLSearchParams(query).get("filter") ?? "";
    const found = filter.startsWith("completedOn")
      ? finished()
      : filter.startsWith("archivedOn")
        ? archived()
        : tasks.items.filter((t) => filter !== "ended=false" || !ended(t)).map(summary);
    return Response.json(spelled(v1Tasks(tasks.position, found)));
  }
  if (path === "/api/v1/milestones") {
    const named = [...decodeURIComponent(query).matchAll(/id = "([^"]+)"/g)].map((m) => m[1]);
    const held = [...tasks.items, ...(tasks.settled as typeof tasks.items)].map(milestoneOf);
    return Response.json(spelled(v1Milestones(named.length ? named : held)));
  }
  if (path === "/api/v1/sessions")
    return Response.json(spelled({ sessions: [], nextPageToken: "", position: tasks.position }));
  /** A machine's record, as both the list and the read by name answer it, with the `drawing` its own path answers. */
  function definition(name: string) {
    const machine = board.machines.find((m) => m.name === name) as (typeof MACHINE & { record?: object }) | undefined;
    return (
      machine && {
        name,
        states: machine.states.map(({ name: label, ...s }) => ({ ...s, label })),
        transitions: [],
        children: [],
        parents: [],
        drawing: { levels: [], review: null },
        ...machine.record,
      }
    );
  }
  if (path === "/api/v1/machines")
    return Response.json(spelled({ machines: board.machines.map((m) => definition(m.name)), nextPageToken: "" }));
  const stored = (tasks.machineTasks ?? []) as { machine: string; id: string; task?: string }[];
  const [, drawn] = /^\/api\/v1\/machines\/([^/]+)\/drawing$/.exec(path) ?? [];
  if (drawn) return Response.json(spelled(definition(drawn)!.drawing));
  const [, name, history] = /^\/api\/v1\/machines\/([^/]+)(\/history)?$/.exec(path) ?? [];
  // as the server answers: `taskId=` keeps the tasks named, `open=true` no Done task
  const filter = new URLSearchParams(query).get("filter") ?? "";
  const named = [...filter.matchAll(/taskId=([^ ]+)/g)].map((m) => m[1]);
  const asked = (r: { task?: string }) =>
    filter.startsWith("open=true")
      ? tasks.items.some((t) => t.id === r.task && t.state !== (board.roles as { done?: string }).done)
      : !named.length || named.includes(r.task!);
  if (history)
    return Response.json(spelled(v1History(stored.filter((r) => (name === "-" || r.machine === name) && asked(r)))));
  if (name) {
    const found = definition(name);
    return found ? Response.json(spelled(found)) : new Response("{}", { status: 404 });
  }
  return undefined;
}

/** A server's side of the page's requests: the reads answer at once, each subscription is a body the test pushes `next` frames into and that pings every PING_MS until `silent`. */
function server(read: typeof READ = READ) {
  const seen: string[] = [];
  const open: Record<string, ReadableStreamDefaultController<Uint8Array>> = {};
  const pings: Record<string, () => void> = {};
  const gone = new Set<string>();
  const control = {
    down: false,
    failRead: false,
    hold: false,
    hang: false,
    silent: false,
    stall: false,
    hangJobs: false,
    badProgress: false,
  };
  const never = (init?: RequestInit) =>
    new Promise<Response>((_, fail) => init?.signal?.addEventListener("abort", () => fail(init.signal?.reason)));
  const holds: (() => void)[] = [];
  const models: string[] = [];
  /** The signal of each jobs read, in the order asked. */
  const jobSignals: AbortSignal[] = [];
  const operations: string[] = [];
  let rest = false; // whether the open tasks stream is GET /api/v1/stream, whose events each hold a health, a task or a session
  let combined: ReadableStreamDefaultController<Uint8Array> | undefined;
  const post = async (url: string, init?: RequestInit) => {
    if (control.down) throw new Error("unreachable");
    const body =
      url === "/graphql" ? (JSON.parse(String(init?.body)) as { query: string; operationName?: string }) : null;
    if (body?.operationName) operations.push(body.operationName);
    // a view's document holds its query and its subscription both: the operation it names says which one runs
    const events = url.startsWith("/api/v1/stream?");
    const jobsEvents = url.startsWith("/api/v1/jobs?from=");
    const field =
      url === "/api/v1/health"
        ? "health"
        : jobsEvents
          ? "jobs"
          : events
            ? "tasks"
            : body?.operationName
              ? /Changes$/.test(body.operationName)
                ? "tasks"
                : undefined
              : /subscription[^{]*{\s*(\w+)/.exec(body?.query ?? "")?.[1];
    // the one request that stands for a view's read: each view's first draw waits on the Board
    const model = url === "/api/v1/board";
    if (url === JOBS_READ) jobSignals.push(init!.signal!);
    if (model) models.push(url);
    seen.push(field ?? (url === "/graphql" || model ? "read" : url));
    if (events) rest = true;
    else if (field === "tasks") rest = false;
    if (url === TRACE && control.badProgress) return new Response("not json");
    const [, on, id] = /^\/api\/v1\/machines\/([^/]+)\/history\?pageSize=500&filter=taskId%3D([^%&]+)$/.exec(url) ?? [];
    if (on)
      return Response.json(
        spelled(
          v1History(id === "TASK-1" ? [LANE_ROW, ...ROWS].filter((r) => on === "-" || r.machine === on) : [], true),
        ),
      );
    if (url === JOBS_READ) return control.hangJobs ? never(init) : Response.json(spelled(JOBS));
    if (!field && (url === "/graphql" || model)) {
      if (control.hang) return never(init);
      if (control.failRead || control.hold) await new Promise<void>((go) => holds.push(go));
      if (control.failRead) return new Response("{}", { status: 500 });
    }
    if (field && gone.delete(field)) return new Response("{}", { status: 410 });
    if (field && control.stall) return never(init);
    if (field) {
      let ping: ReturnType<typeof setInterval>;
      const quiet = () => clearInterval(ping);
      return new Response(
        new ReadableStream<Uint8Array>({
          start: (c) => {
            [open[field], pings[field], ping] = [
              c,
              quiet,
              setInterval(() => control.silent || c.enqueue(PING), PING_MS),
            ];
            // the one stream of a drawn Board carries its health and sessions beside its tasks
            if (events) {
              [combined, open.health, open.sessions, open.account] = [c, c, c, c];
              [pings.health, pings.sessions] = [quiet, quiet];
            }
            // as fetch errors an aborted body; one `end` already closed has nothing left to error
            init?.signal?.addEventListener("abort", () => {
              quiet();
              try {
                c.error(init.signal?.reason);
              } catch {
                /* closed */
              }
            });
          },
          cancel: quiet,
        }),
      );
    }
    return listed(url, read) ?? Response.json(spelled({ data: read }));
  };
  const push = (field: string, data: unknown) => {
    // a fixture's change or session, as the page's stream sends it
    const wire = (value: unknown) =>
      open[field] !== combined
        ? value
        : field === "tasks"
          ? v1Change(value as object)
          : field === "sessions"
            ? v1Session(value as object)
            : value;
    const one = open[field] === combined && {
      [field === "tasks" ? "task" : field === "sessions" ? "session" : field]: wire(data),
    };
    open[field].enqueue(
      new TextEncoder().encode(
        `event: next\ndata: ${JSON.stringify(spelled(one || (field === "jobs" || field === "health" || (field === "tasks" && rest) ? data : { data: { [field]: data } })))}\n\n`,
      ),
    );
  };
  const end = (field: string) => {
    pings[field]();
    open[field].close();
  };
  const release = () => holds.splice(0).forEach((go) => go());
  return {
    post,
    seen,
    operations,
    models,
    jobSignals,
    push,
    end,
    gone,
    control,
    release,
    reads: () => seen.filter((q) => q === "read").length,
  };
}

const lanes = (sky: Snapshot) =>
  sky.flows.find((f) => f.name === "board")!.agents.map((a) => `${a.id}:${lower(a.state)}`);

describe("openStream", () => {
  beforeEach(() => void vi.useFakeTimers());
  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    vi.useRealTimers();
  });

  it.each([
    ["kanban", ["/api/v1/stream?from=7&sessions=true&accounts=true"]],
    ["star-map", ["/api/v1/stream?from=7", "/api/v1/jobs?from=3"]],
  ] as const)(
    "holds open on the %s only %j once the Board is drawn, so a second tab has connections left to read with",
    async (view, held) => {
      const s = server();
      const opened: [string, AbortSignal][] = [];
      const post = (url: string, init?: RequestInit) => {
        if ((init?.headers as Record<string, string> | undefined)?.accept === "text/event-stream")
          opened.push([url, init!.signal!]);
        return s.post(url, init);
      };
      const stream = openStream({ snapshot: () => {}, live: () => {} }, post, undefined, view);
      await vi.advanceTimersByTimeAsync(0);
      s.push("health", HEALTH);
      await vi.advanceTimersByTimeAsync(0);

      expect(opened.filter(([, signal]) => !signal.aborted).map(([url]) => url)).toEqual(held);
      stream.close();
    },
  );

  it("sends no other read of the Kanban's until its first cards are on screen", async () => {
    const s = server({
      ...READ,
      tasks: { ...READ.tasks, items: [{ ...task("TASK-1", "ready"), milestone: { key: "m-7" } }] },
    });
    const asked: string[] = [],
      skies: Snapshot[] = [];
    let show = () => {};
    const shown = new Promise<void>((go) => (show = go));
    const stream = openStream(
      { snapshot: (sky) => void skies.push(sky), live: () => {}, shown: () => shown },
      (url, init) => (asked.push(url.split("?")[0]), s.post(url, init)),
      undefined,
      "kanban",
    );
    await vi.advanceTimersByTimeAsync(0);

    expect([asked, lanes(skies.at(-1)!)]).toEqual([
      [
        "/api/v1/health",
        "/api/v1/tasks",
        "/api/v1/board",
        "/api/v1/machines/board",
        "/api/v1/taskRelations",
        "/api/v1/milestones",
      ],
      ["TASK-1:ready"],
    ]);

    show();
    await vi.advanceTimersByTimeAsync(0);
    expect(asked.slice(6).sort()).toEqual([
      "/api/v1/machines",
      "/api/v1/machines/-/history",
      "/api/v1/milestones",
      "/api/v1/sessions",
      "/api/v1/stream",
      "/api/v1/taskKinds",
      "/api/v1/tasks",
    ]);
    stream.close();
  });

  it("gives each card its unfinished waits alone, finished tasks too", async () => {
    const wait = (key: string, done: boolean) => ({
      kind: "TASK" as const,
      task: { key },
      done,
      source: null,
      criterion: null,
    });
    const waiting = (id: string, state: string) => ({
      ...task(id, state),
      dependencies: [wait("TASK-2", true), wait("TASK-4", false)],
    });
    const s = server({
      ...FINISHING,
      tasks: { ...READ.tasks, items: [waiting("TASK-1", "ready"), task("TASK-2", "done"), waiting("TASK-3", "done")] },
    });
    const skies: Snapshot[] = [];
    let show = () => {};
    const shown = new Promise<void>((go) => (show = go));
    const stream = openStream(
      { snapshot: (sky) => void skies.push(sky), live: () => {}, shown: () => shown },
      s.post,
      undefined,
      "kanban",
    );
    const waits = () =>
      Object.fromEntries(
        skies
          .at(-1)!
          .flows.find((f) => f.name === "board")!
          .agents.map((a) => [a.id, (a.dependencies ?? []).join()]),
      );
    await vi.advanceTimersByTimeAsync(0);
    const first = waits();

    show();
    await vi.advanceTimersByTimeAsync(0);
    s.push("health", HEALTH);
    await vi.advanceTimersByTimeAsync(0);

    expect([first, waits()]).toEqual([
      { "TASK-1": "TASK-4" },
      { "TASK-1": "TASK-4", "TASK-2": "", "TASK-3": "TASK-4" },
    ]);
    stream.close();
  });

  it("reads the Kanban's first cards again when it reconnects, and shows what changed while it was away", async () => {
    const items = [task("TASK-1", "ready")];
    const s = server({ ...READ, tasks: { ...READ.tasks, items } });
    const account = { name: "second", harness: "claude-code", liveSessions: 0, state: "down" };
    const post: typeof s.post = async (url, init) =>
      url === "/api/v1/accounts" ? Response.json(spelled({ accounts: [account] })) : s.post(url, init);
    const skies: Snapshot[] = [];
    const stream = openStream({ snapshot: (sky) => void skies.push(sky), live: () => {} }, post, undefined, "kanban");
    await vi.advanceTimersByTimeAsync(0);
    s.push("health", HEALTH);
    await vi.advanceTimersByTimeAsync(0);
    s.push("account", account);
    s.push("account", { ...account, name: "removed" });
    await vi.advanceTimersByTimeAsync(0);

    items.push(task("TASK-2", "ready"));
    s.end("tasks");
    await vi.advanceTimersByTimeAsync(10);
    s.push("health", HEALTH);
    await vi.advanceTimersByTimeAsync(0);

    expect([s.models, lanes(skies.at(-1)!)]).toEqual([
      ["/api/v1/board", "/api/v1/board"],
      ["TASK-1:ready", "TASK-2:ready"],
    ]);
    // an account the page held stays drawn until the new stream sends it, unless it left settings
    expect(skies.at(-1)!.accounts).toEqual([spelled(account)]);
    stream.close();
  });

  it("reads the Done cards a view keeps past a day behind the first ones", async () => {
    keepBootRead(Promise.resolve({ board: { kanban: { keep: "hours", hours: 72 } } }));
    const s = server({ ...READ, board: { ...READ.board, roles: { ...READ.board.roles, done: "done" } as never } });
    const older = { ...task("TASK-9", "done"), entered: Date.now() / 1000 - 100_000 };
    const asked: string[] = [],
      skies: Snapshot[] = [];
    const stream = openStream(
      { snapshot: (sky) => void skies.push(sky), live: () => {} },
      (url, init) => {
        if (url.startsWith("/api/v1/tasks?")) asked.push(decodeURIComponent(url));
        return url.includes("completedOn")
          ? Promise.resolve(Response.json(spelled(v1Tasks(7, [summary(older)]))))
          : s.post(url, init);
      },
      undefined,
      "kanban",
    );
    await vi.advanceTimersByTimeAsync(0);
    s.push("health", HEALTH);
    await vi.advanceTimersByTimeAsync(0);

    const [open, finished] = asked.map((url) => url.split("&filter=")[1]);
    const from = /^completedOn >= "([^"]+)"$/.exec(finished ?? "")?.[1];
    expect([asked.length, open, Date.parse(from!) < Date.now() - 2 * 86_400_000]).toEqual([2, "ended=false", true]);
    expect([lanes(skies[0]), lanes(skies.at(-1)!)]).toEqual([["TASK-1:ready"], ["TASK-1:ready", "TASK-9:done"]]);
    stream.close();
    keepBootRead(Promise.resolve(undefined));
  });

  /** A browser's window and document, which the test signals on: the network's return and the page being shown or hidden. */
  function browser() {
    const events = Object.assign(new EventTarget(), { visibilityState: "visible" });
    vi.stubGlobal("addEventListener", events.addEventListener.bind(events));
    vi.stubGlobal("document", events);
    const signal = async (type: "online" | "visibilitychange", visibility = "visible") => {
      events.visibilityState = visibility;
      events.dispatchEvent(new Event(type));
      await vi.advanceTimersByTimeAsync(0);
    };
    return { signal };
  }

  it("starts a new connection when a dropped page's network returns, giving up the read left hanging", async () => {
    const { signal } = browser();
    const s = server();
    const reads: AbortSignal[] = [];
    const post = (url: string, init?: RequestInit) => {
      if (url === "/api/v1/board") reads.push(init!.signal!);
      return s.post(url, init);
    };
    const stream = openStream({ snapshot: () => {}, live: () => {} }, post, undefined, "kanban");
    await vi.advanceTimersByTimeAsync(0);
    s.push("health", HEALTH);
    await vi.advanceTimersByTimeAsync(0);
    s.control.hang = true;
    s.end("tasks");
    await vi.advanceTimersByTimeAsync(10);

    s.control.hang = false;
    await signal("online");

    expect(reads.map((read) => read.aborted)).toEqual([false, true, false]);
    stream.close();
  });

  it("starts a new connection at once when a dropped page is shown again, and none while the page is live", async () => {
    const { signal } = browser();
    const s = server();
    const stream = openStream({ snapshot: () => {}, live: () => {} }, s.post, undefined, "kanban");
    const connect = async () => {
      s.push("health", HEALTH);
      await vi.advanceTimersByTimeAsync(0);
    };
    const shownAndOnline = async () => {
      await signal("visibilitychange");
      await signal("online");
      return s.models.length;
    };
    await vi.advanceTimersByTimeAsync(0);
    await connect();
    const live = await shownAndOnline();

    s.control.down = true;
    s.end("tasks");
    await vi.advanceTimersByTimeAsync(2 * RETRY_CAP_MS); // the next retry is now RETRY_CAP_MS away
    s.control.down = false;
    await signal("visibilitychange", "hidden");
    const hidden = s.models.length;
    await signal("visibilitychange");
    const again = s.models.length;
    await connect();
    const back = await shownAndOnline();
    await vi.advanceTimersByTimeAsync(RETRY_CAP_MS);

    expect([live, hidden, again, back, s.models.length]).toEqual([1, 1, 2, 2, 2]);
    stream.close();
  });

  it("takes the health, task changes and sessions off the Kanban's one stream", async () => {
    const s = server();
    const skies: Snapshot[] = [],
      builds: string[] = [];
    const stream = openStream(
      { snapshot: (sky) => void skies.push(sky), live: () => {}, build: (id) => void builds.push(id) },
      s.post,
      undefined,
      "kanban",
    );
    await vi.advanceTimersByTimeAsync(0);
    s.push("health", HEALTH);
    await vi.advanceTimersByTimeAsync(0);

    const session = { session: "s-1", harness: "claude-code", task: { uuid: "u-1", key: "TASK-1" }, state: "working" };
    s.push("health", { ...HEALTH, build: "b2" });
    s.push("tasks", { position: 8, id: "TASK-1", event: null, card: summary(task("TASK-1", "done")) });
    s.push("sessions", session);
    await vi.advanceTimersByTimeAsync(0);

    expect([builds, lanes(skies.at(-1)!), skies.at(-1)!.sessions]).toEqual([
      ["b2"],
      ["TASK-1:done"],
      [spelled(v1Session(session))],
    ]);
    stream.close();
  });

  it("reads the times in the read index.html's head started as epoch seconds, as every later read does", async () => {
    const s = server();
    const skies: Snapshot[] = [];
    const head = [...page.matchAll(/<script>([\s\S]*?)<\/script>/g)][0][1];
    const win: { location: { search: string }; __boot: object; __earlyRead?: unknown } = Object.assign(
      { location: { search: "?view=kanban" }, __boot: {} },
      { addEventListener: () => {} },
    );
    const written = {
      ...READ,
      tasks: {
        ...READ.tasks,
        items: [
          {
            ...task("TASK-1", "ready"),
            created: "1970-01-01T00:01:40.000000Z",
            entered: "1970-01-01T00:03:20Z",
          } as never,
        ],
      },
    };
    new Function("window", "fetch", head)(win, (url: string) => Promise.resolve(listed(url, written)!));
    vi.stubGlobal("__earlyRead", win.__earlyRead);
    const stream = openStream({ snapshot: (sky) => void skies.push(sky), live: () => {} }, s.post, undefined, "kanban");
    await vi.advanceTimersByTimeAsync(0);
    s.push("health", HEALTH);
    await vi.advanceTimersByTimeAsync(0);

    const card = skies.at(-1)!.flows.find((f) => f.name === "board")!.agents[0];
    expect([card.created, card.entered]).toEqual([100, 200]);
    stream.close();
    vi.unstubAllGlobals();
  });

  it("takes the read index.html's head started, so the page asks for the board once, and reads again itself after a drop", async () => {
    const s = server();
    const skies: Snapshot[] = [];
    const head = [...page.matchAll(/<script>([\s\S]*?)<\/script>/g)][0][1];
    const asked: string[] = [];
    const win: { location: { search: string }; __boot: object; __earlyRead?: unknown } = Object.assign(
      { location: { search: "?view=kanban" }, __boot: {} },
      { addEventListener: () => {} },
    );
    new Function("window", "fetch", head)(win, (url: string, init: RequestInit) => {
      asked.push(url === "/graphql" ? JSON.parse(String(init.body)).operationName : url);
      return Promise.resolve(listed(url, READ)!);
    });
    vi.stubGlobal("__earlyRead", win.__earlyRead);
    const stream = openStream({ snapshot: (sky) => void skies.push(sky), live: () => {} }, s.post, undefined, "kanban");
    await vi.advanceTimersByTimeAsync(0);
    s.push("health", HEALTH);
    await vi.advanceTimersByTimeAsync(0);

    expect([asked, s.seen.filter((q) => q === "read"), lanes(skies.at(-1)!), s.seen.includes("tasks")]).toEqual([
      [
        OPEN_LIST,
        "/api/v1/board",
        "/api/v1/machines/board",
        "/api/v1/taskRelations?pageSize=1000&filter=done%3Dfalse",
        "/api/v1/milestones?pageSize=250&filter=closed%3Dfalse",
      ],
      [],
      ["TASK-1:ready"],
      true,
    ]);
    // the whole load, what follows the cards included, names no machine
    expect(s.seen.filter((url) => /\/machines\/(?!-)/.test(url))).toEqual([]);
    expect((globalThis as { __earlyRead?: unknown }).__earlyRead).toBeUndefined();

    s.end("tasks");
    await vi.advanceTimersByTimeAsync(0);
    expect(s.reads()).toBe(1);
    stream.close();
    vi.unstubAllGlobals();
  });

  it("counts the milestones its cards name in one read, asked behind them", async () => {
    const items = [{ ...task("TASK-1", "ready"), milestone: { key: "m-7" } }];
    const s = server({ ...READ, tasks: { ...READ.tasks, items } });
    const skies: Snapshot[] = [];
    const stream = openStream({ snapshot: (sky) => void skies.push(sky), live: () => {} }, s.post, undefined, "kanban");
    await vi.advanceTimersByTimeAsync(0);
    s.push("health", HEALTH);
    await vi.advanceTimersByTimeAsync(0);

    expect(s.seen.filter((url) => url.includes("/milestones"))).toEqual([
      "/api/v1/milestones?pageSize=250&filter=closed%3Dfalse",
      `/api/v1/milestones?pageSize=250&filter=${encodeURIComponent('id = "m-7"')}`,
    ]);
    expect(skies.at(-1)!.milestones).toMatchObject([{ milestone: "m-7" }]);
    stream.close();
  });

  it("draws the board's cards when the read of the milestones they name is refused", async () => {
    const items = [{ ...task("TASK-1", "ready"), milestone: { key: "m-7" } }];
    const s = server({ ...READ, tasks: { ...READ.tasks, items } });
    const refused: typeof s.post = (url, init) =>
      url.startsWith("/api/v1/milestones") ? Promise.resolve(new Response("{}", { status: 500 })) : s.post(url, init);
    const skies: Snapshot[] = [];
    const stream = openStream(
      { snapshot: (sky) => void skies.push(sky), live: () => {} },
      refused,
      undefined,
      "kanban",
    );
    await vi.advanceTimersByTimeAsync(0);
    s.push("health", HEALTH);
    await vi.advanceTimersByTimeAsync(0);

    expect([skies.map(lanes).at(-1), skies.at(-1)!.milestones]).toEqual([["TASK-1:ready"], []]);
    stream.close();
  });

  it("reconnects with no delay after each drop of a stream that had answered", async () => {
    const s = server();
    const stream = openStream({ snapshot: () => {}, live: () => {} }, s.post, undefined, "kanban");
    await vi.advanceTimersByTimeAsync(0);
    for (const reads of [2, 3]) {
      s.push("health", HEALTH);
      await vi.advanceTimersByTimeAsync(0);
      s.end("tasks");
      await vi.advanceTimersByTimeAsync(10);

      expect(s.reads()).toBe(reads);
    }
    stream.close();
  });

  /** What index.html's head leaves in `__earlyRead` when it opens on `search`, its reads answered over `read`. */
  const headRead = (
    search: string,
    read = READ,
    fetcher: (url: string, init: RequestInit) => Promise<Response> = (url) =>
      Promise.resolve(listed(url, read) ?? Response.json(spelled(JOBS))),
  ) => {
    const head = [...page.matchAll(/<script>([\s\S]*?)<\/script>/g)][0][1];
    const win: { location: { search: string }; __boot: object; __earlyRead?: unknown } = Object.assign(
      { location: { search }, __boot: { prefs: { opensOn: "star-map" } } },
      { addEventListener: () => {} },
    );
    new Function("window", "fetch", head)(win, fetcher);
    return win.__earlyRead;
  };

  it.each([
    ["takes the head's first read of the view it opens", "?view=star-map", 0],
    ["asks for its own first reads when the head read another view", "?view=kanban", 4],
  ])("on the Star Map, %s", async (_, search, reads) => {
    const s = server();
    const skies: Snapshot[] = [],
      asked: string[] = [];
    vi.stubGlobal("__earlyRead", headRead(search));
    const stream = openStream(
      { snapshot: (sky) => void skies.push(sky), live: () => {} },
      (url, init) => (asked.push(url), s.post(url, init)),
      undefined,
      "star-map",
    );
    await vi.advanceTimersByTimeAsync(0);
    s.push("health", HEALTH);
    await vi.advanceTimersByTimeAsync(0);

    const first = [OPEN_LIST, OPEN, "/api/v1/board", "/api/v1/machines?view=FULL&pageSize=25"];
    expect([asked.filter((url) => first.includes(url)).length, lanes(skies.at(-1)!)]).toEqual([
      reads,
      ["TASK-1:ready"],
    ]);
    stream.close();
    vi.unstubAllGlobals();
  });

  it("hands the Star Map the tied jobs the jobs list leaves out, beside the jobs it lists", async () => {
    const s = server();
    const skies: Snapshot[] = [];
    const tied = [{ name: "temporal/weekly", status: "succeeded", finishedAt: "2026-10-01T00:00:00Z" }];
    const stream = openStream(
      { snapshot: (sky) => void skies.push(sky), live: () => {} },
      (url, init) =>
        url === JOBS_READ ? Promise.resolve(Response.json(spelled({ ...JOBS, tied }))) : s.post(url, init),
      undefined,
      "star-map",
    );
    await vi.advanceTimersByTimeAsync(0);
    s.push("health", HEALTH);
    await vi.advanceTimersByTimeAsync(0);

    const sky = skies.at(-1)!;
    expect([sky.tied, sky.dags, sky.jobs?.rows]).toEqual([spelled(tied), [], []]);
    stream.close();
    vi.unstubAllGlobals();
  });

  it("hands over the tied jobs of a jobs read asked for after the Board is drawn", async () => {
    const s = server();
    const skies: Snapshot[] = [];
    const tied = [{ name: "temporal/weekly", status: "succeeded", finishedAt: "2026-10-01T00:00:00Z" }];
    const post = async (url: string, init?: RequestInit) =>
      url === JOBS_READ ? Response.json(spelled({ ...JOBS, tied })) : s.post(url, init);
    const stream = openStream({ snapshot: (sky) => void skies.push(sky), live: () => {} }, post, undefined, "kanban");
    await vi.advanceTimersByTimeAsync(0);
    s.push("health", HEALTH);
    await vi.advanceTimersByTimeAsync(0);
    stream.wantJobs();
    await vi.advanceTimersByTimeAsync(0);

    expect([skies.at(-1)!.jobsRead, skies.at(-1)!.tied]).toEqual([true, spelled(tied)]);
    stream.close();
  });

  it("asks for the jobs once the map is drawn, while the lists behind it are still unanswered", async () => {
    const s = server();
    const stream = openStream(
      { snapshot: () => {}, live: () => {} },
      (url, init) => (url.includes("completedOn") ? new Promise<Response>(() => {}) : s.post(url, init)),
      undefined,
      "star-map",
    );
    await vi.advanceTimersByTimeAsync(0);

    expect(s.seen).toEqual(expect.arrayContaining(["read", JOBS_READ]));
    stream.close();
  });

  it("reads again itself when the read index.html's head started never answers", async () => {
    const s = server();
    vi.stubGlobal("__earlyRead", { name: "kanban", urls: { "/api/v1/board": new Promise<Response>(() => {}) } });
    // the native timeout signal ignores the fake clock
    vi.spyOn(AbortSignal, "timeout").mockImplementation((ms) => {
      const c = new AbortController();
      setTimeout(() => c.abort(new DOMException("timed out", "TimeoutError")), ms);
      return c.signal;
    });
    const stream = openStream({ snapshot: () => {}, live: () => {} }, s.post, undefined, "kanban");
    await vi.advanceTimersByTimeAsync(READ_TIMEOUT_MS + RETRY_CAP_MS);

    expect(s.reads()).toBe(1);
    stream.close();
    vi.unstubAllGlobals();
  });

  it("draws the board when the browser aborted the read index.html's head started", async () => {
    const s = server();
    const skies: Snapshot[] = [];
    const aborted = Promise.reject(new TypeError("Failed to fetch"));
    aborted.catch(() => {});
    vi.stubGlobal("__earlyRead", { name: "kanban", urls: { "/api/v1/board": aborted } });
    const stream = openStream({ snapshot: (sky) => void skies.push(sky), live: () => {} }, s.post, undefined, "kanban");
    await vi.advanceTimersByTimeAsync(RETRY_CAP_MS);
    s.push("health", HEALTH);
    await vi.advanceTimersByTimeAsync(0);

    expect(lanes(skies.at(-1)!)).not.toEqual([]);
    stream.close();
    vi.unstubAllGlobals();
  });

  it("reads again itself when the read index.html's head started answers but never finishes its body", async () => {
    const s = server();
    vi.stubGlobal("__earlyRead", {
      name: "star-map",
      urls: {
        "/api/v1/board": Promise.resolve({
          ok: true,
          json: () => spelled(new Promise(() => {})),
        } as unknown as Response),
      },
    });
    vi.spyOn(AbortSignal, "timeout").mockImplementation((ms) => {
      const c = new AbortController();
      setTimeout(() => c.abort(new DOMException("timed out", "TimeoutError")), ms);
      return c.signal;
    });
    const stream = openStream({ snapshot: () => {}, live: () => {} }, s.post);
    await vi.advanceTimersByTimeAsync(READ_TIMEOUT_MS + RETRY_CAP_MS);

    expect(s.reads()).toBe(1);
    stream.close();
    vi.unstubAllGlobals();
  });

  it("reads the board once, then fires no request while changes arrive over its subscriptions, whatever the clock", async () => {
    const s = server();
    const skies: Snapshot[] = [];
    const stream = openStream({ snapshot: (sky) => void skies.push(sky), live: () => {} }, s.post);
    await vi.advanceTimersByTimeAsync(0);
    s.push("health", HEALTH);
    await vi.advanceTimersByTimeAsync(0);
    expect(lanes(skies.at(-1)!)).toEqual(["TASK-1:ready"]);

    const requests = s.seen.length;
    s.push("tasks", changed("TASK-1", { state: "done" }));
    await vi.advanceTimersByTimeAsync(0);
    expect(lanes(skies.at(-1)!)).toEqual(["TASK-1:done"]);
    s.push("tasks", changed("TASK-2", {}, 9));
    await vi.advanceTimersByTimeAsync(24 * 3600 * 1000);
    expect(lanes(skies.at(-1)!)).toEqual(["TASK-1:done", "TASK-2:ready"]);
    expect(s.seen.length).toBe(requests);
    stream.close();
  });

  it("hands a task's model and effort to its card as two fields, each empty when the task names none", async () => {
    const skies: Snapshot[] = [];
    const s = server({
      ...READ,
      tasks: {
        ...READ.tasks,
        items: [
          { ...task("TASK-1", "ready"), model: "deep", effort: "low" },
          { ...task("TASK-2", "ready"), model: null, effort: null },
        ] as never,
      },
    });
    const stream = openStream({ snapshot: (sky) => void skies.push(sky), live: () => {} }, s.post, undefined, "kanban");
    await vi.advanceTimersByTimeAsync(0);
    const agents = skies[0].flows.find((f) => f.name === "board")!.agents;
    expect(agents.map((a) => [a.model, a.effort])).toEqual([
      [said("deep"), said("low")],
      ["", ""],
    ]);
    stream.close();
  });

  const changed = (id: string, over: object = {}, position = 8) => ({
    position,
    id,
    event: null,
    card: summary({ ...task(id, "ready"), ...over }),
  });

  it("drops the connection when the board's machine read is refused, rather than drawing an empty Board", async () => {
    const s = server({ ...READ, board: { ...READ.board, machines: [] } });
    const skies: Snapshot[] = [];
    const stream = openStream({ snapshot: (sky) => void skies.push(sky), live: () => {} }, s.post, undefined, "kanban");
    await vi.advanceTimersByTimeAsync(RETRY_CAP_MS);
    expect(skies).toEqual([]);
    expect(s.reads()).toBeGreaterThan(1);
    stream.close();
  });

  it("drops the connection when a rows read is refused, rather than leaving the status lines blank", async () => {
    const s = server({ ...READ, board: { ...READ.board, machines: [MACHINE, { ...MACHINE, name: "harness" }] } });
    const post = async (url: string, init?: RequestInit) =>
      url.startsWith("/api/v1/machines/-/history") ? new Response("{}", { status: 404 }) : s.post(url, init);
    const skies: Snapshot[] = [];
    const stream = openStream({ snapshot: (sky) => void skies.push(sky), live: () => {} }, post, undefined, "kanban");
    await vi.advanceTimersByTimeAsync(RETRY_CAP_MS);
    expect(s.models.length).toBeGreaterThan(1);
    stream.close();
  });

  it("takes every Task's status and phase rows from one read on a Kanban load, however many are working", async () => {
    const working = ["TASK-1", "TASK-2", "TASK-3"];
    const row = (machine: string, id: string) => ({ ...ROWS[0]!, machine, id, task: id, title: id });
    const s = server({
      ...READ,
      tasks: {
        ...READ.tasks,
        items: [...working.map((id) => task(id, "in_progress")), task("TASK-4", "ready"), task("TASK-5", "ready")],
        machineTasks: [
          ...[...working, "TASK-4"].flatMap((id) => [row("harness", id), row("build", id)]),
          { ...row("harness", "TASK-5"), state: null, trail: [] }, // its state was never recorded
        ] as never,
      },
      board: {
        ...BUILT.board,
        machines: [...BUILT.board.machines, { ...MACHINE, name: "harness" }],
        roles: { ...READ.board.roles, working: "in_progress" } as typeof READ.board.roles,
      },
    });
    const skies: Snapshot[] = [];
    const stream = openStream({ snapshot: (sky) => void skies.push(sky), live: () => {} }, s.post, undefined, "kanban");
    await vi.advanceTimersByTimeAsync(0);

    const drawn = (machine: string) =>
      skies
        .at(-1)!
        .flows.find((f) => f.name === machine)!
        .agents.map((a) => a.id)
        .sort();
    expect([s.seen.filter((q) => q.includes("/history")), drawn("harness"), drawn("build")]).toEqual([
      [OPEN],
      [...working, "TASK-4"],
      working,
    ]);
    stream.close();
  });

  it("reads by name the status rows of a Done task the list holds, which the open read leaves out", async () => {
    const row = (id: string) => ({ ...ROWS[0]!, machine: "harness", id, task: id, title: id });
    const s = server({
      ...FINISHING,
      tasks: {
        ...READ.tasks,
        items: [task("TASK-1", "ready"), task("TASK-2", "done")],
        machineTasks: [row("TASK-1"), row("TASK-2")] as never,
      },
      board: { ...FINISHING.board, machines: [MACHINE, { ...MACHINE, name: "harness" }] },
    });
    const skies: Snapshot[] = [];
    const stream = openStream({ snapshot: (sky) => void skies.push(sky), live: () => {} }, s.post, undefined, "kanban");
    await vi.advanceTimersByTimeAsync(0);

    const harness = skies.at(-1)!.flows.find((f) => f.name === "harness")!.agents;
    expect([s.seen.filter((q) => q.includes("/history")), harness.map((a) => a.id).sort()]).toEqual([
      [OPEN, "/api/v1/machines/harness/history?pageSize=500&filter=taskId%3DTASK-2%20AND%20latest%3Dtrue"],
      ["TASK-1", "TASK-2"],
    ]);
    stream.close();
  });

  it("draws a Done Task no one archived as a card, and one that left the Board as settled alone", async () => {
    const gone = {
      id: "TASK-3",
      state: "done",
      at: Date.now() / 1000 - 60,
      title: "Shipped",
      model: "p",
      labels: [],
      milestone: "",
    };
    const s = server({
      ...FINISHING,
      tasks: { ...READ.tasks, items: [task("TASK-1", "ready"), task("TASK-2", "done")], settled: [gone] as never },
    });
    const skies: Snapshot[] = [];
    const stream = openStream({ snapshot: (sky) => void skies.push(sky), live: () => {} }, s.post, undefined, "kanban");
    await vi.advanceTimersByTimeAsync(0);

    expect([lanes(skies.at(-1)!), Object.keys(skies.at(-1)!.settled)]).toEqual([
      ["TASK-1:ready", "TASK-2:done"],
      ["TASK-3"],
    ]);
    stream.close();
  });

  it("draws the Kanban's cards before its rows answer, partial, then fills the rows in", async () => {
    const step = { state: "working", event: "TURN", at: 300 };
    const row = {
      machine: "harness",
      id: "TASK-1",
      task: "TASK-1",
      title: "TASK-1",
      model: "",
      state: "working",
      steps: 1,
      active: 300,
    };
    const s = server({
      ...READ,
      board: { ...READ.board, machines: [MACHINE, { ...MACHINE, name: "harness" }] },
      tasks: { ...READ.tasks, machineTasks: [{ ...row, trail: [step] }] as never },
    });
    let answer = () => {};
    const gate = new Promise<void>((go) => (answer = go));
    const post = async (url: string, init?: RequestInit) => {
      if (url.startsWith("/api/v1/machines/-/history")) await gate;
      return s.post(url, init);
    };
    const skies: Snapshot[] = [];
    const stream = openStream({ snapshot: (sky) => void skies.push(sky), live: () => {} }, post, undefined, "kanban");
    await vi.advanceTimersByTimeAsync(0);
    // a status machine's definition is read behind the cards, so its flow is not there ahead of its rows
    const harness = () =>
      skies
        .at(-1)!
        .flows.find((f) => f.name === "harness")
        ?.agents.map((a) => a.state) ?? [];
    expect([
      lanes(skies.at(-1)!),
      harness(),
      skies.at(-1)!.reading,
      skies.at(-1)!.milestones,
      s.seen.includes("tasks"),
    ]).toEqual([["TASK-1:ready"], [], true, null, false]);

    answer();
    await vi.advanceTimersByTimeAsync(0);
    s.push("health", HEALTH);
    await vi.advanceTimersByTimeAsync(0);

    expect([harness(), skies.at(-1)!.reading, skies.at(-1)!.milestones, s.seen.includes("tasks")]).toEqual([
      [said("working")],
      false,
      [],
      true,
    ]);
    stream.close();
  });

  it("reads the Kanban's lists once, then applies each TaskChange: a move, a pull request's checks, a machine's move and a leaving", async () => {
    const s = server({ ...READ, board: { ...READ.board, machines: [MACHINE, { ...MACHINE, name: "harness" }] } });
    const skies: Snapshot[] = [];
    const stream = openStream({ snapshot: (sky) => void skies.push(sky), live: () => {} }, s.post, undefined, "kanban");
    await vi.advanceTimersByTimeAsync(0);
    s.push("health", HEALTH);
    await vi.advanceTimersByTimeAsync(0);
    const requests = s.seen.length;
    const pr = {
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
    const board = () => skies.at(-1)!.flows.find((f) => f.name === "board")!.agents[0];

    s.push(
      "tasks",
      changed("TASK-1", { state: "done", pauseReason: "Task actor fault: x", milestone: { key: "m-1" }, prs: [pr] }),
    );
    await vi.advanceTimersByTimeAsync(0);
    expect(board()).toMatchObject({ state: said("done"), milestone: "m-1", pause_reason: "Task actor fault: x" });
    s.push(
      "tasks",
      changed("TASK-1", {
        state: "done",
        pauseReason: "Task actor fault: x",
        milestone: { key: "m-1" },
        prs: [{ ...pr, checksVerdict: "passed" }],
      }),
    );
    await vi.advanceTimersByTimeAsync(0);
    expect(skies.at(-1)!.pulls!["TASK-1"].map((p) => [p.url, p.checks])).toEqual([
      ["https://github.com/o/r/pull/5", "pass"],
    ]);

    s.push("tasks", {
      position: 9,
      id: "TASK-1",
      card: null,
      event: { id: "e1", machine: "harness", event: "TURN", actor: "agent", from: "idle", to: "working", at: 300 },
    });
    await vi.advanceTimersByTimeAsync(0);
    expect(skies.at(-1)!.flows.find((f) => f.name === "harness")!.agents).toMatchObject([
      {
        id: "TASK-1",
        state: said("working"),
        active: 300,
        steps: 1,
        trail: [{ state: said("working"), event: "TURN", at: 300, id: "e1" }],
      },
    ]);
    s.push("tasks", { position: 10, id: "TASK-1", card: null, event: null });
    await vi.advanceTimersByTimeAsync(0);

    expect([lanes(skies.at(-1)!), skies.at(-1)!.milestone_done, skies.at(-1)!.settled["TASK-1"]?.state]).toEqual([
      [],
      { "m-1": 1 },
      said("done"),
    ]);
    // a card joining a milestone the page has not read reads its key, then its counts; nothing else is asked
    const read = `/api/v1/milestones?pageSize=250&filter=${encodeURIComponent('id = "m-1"')}`;
    expect([s.seen.slice(requests), s.operations]).toEqual([[read, read], []]);
    stream.close();
  });

  it("takes back a settled Task that reopens", async () => {
    const settled = {
      id: "TASK-2",
      state: "done",
      at: 300,
      created: 100,
      title: "TASK-2",
      model: null,
      effort: null,
      milestone: "m-1",
      labels: [],
    };
    const s = server({ ...FINISHING, tasks: { ...READ.tasks, settled: [settled] as never } });
    const skies: Snapshot[] = [];
    const stream = openStream({ snapshot: (sky) => void skies.push(sky), live: () => {} }, s.post);
    await vi.advanceTimersByTimeAsync(0);
    s.push("health", HEALTH);
    await vi.advanceTimersByTimeAsync(0);

    s.push("tasks", changed("TASK-2", {}, 9));
    await vi.advanceTimersByTimeAsync(0);

    expect([lanes(skies.at(-1)!), skies.at(-1)!.settled]).toEqual([["TASK-1:ready", "TASK-2:ready"], {}]);
    stream.close();
  });

  it("hands over who froze a task, from the read and from a change, as the frozen its card draws", async () => {
    const frozen = { by: "operator", at: "2026-11-29 03:16", reason: "hold for the round" };
    const s = server({ ...READ, tasks: { ...READ.tasks, items: [{ ...task("TASK-1", "ready"), frozen }] as never } });
    const skies: Snapshot[] = [];
    const stream = openStream({ snapshot: (sky) => void skies.push(sky), live: () => {} }, s.post);
    await vi.advanceTimersByTimeAsync(0);
    s.push("health", HEALTH);
    await vi.advanceTimersByTimeAsync(0);
    const held = () =>
      skies
        .at(-1)!
        .flows.find((f) => f.name === "board")!
        .agents.find((a) => a.id === "TASK-1")!.frozen;
    expect(held()).toEqual(frozen);

    s.push("tasks", changed("TASK-1", { frozen: null }));
    await vi.advanceTimersByTimeAsync(0);
    expect(held()).toBeFalsy();
    stream.close();
  });

  it("holds a milestone it is sent and the dependencies on its card as keys, `#N` naming a criterion waited on", async () => {
    const linked = {
      ...task("TASK-1", "ready"),
      milestone: { key: "m-1" },
      dependencies: [
        { kind: "TASK" as const, source: null, task: { key: "TASK-5" }, criterion: null },
        { kind: "TASK" as const, source: null, task: { key: "TASK-6" }, criterion: 2 },
        {
          kind: "INCIDENT" as const,
          source: { producer: "incident", key: "ci.wedged" } as unknown as null,
          task: { key: "TASK-7" },
          criterion: null,
        },
      ],
    };
    const s = server({ ...READ, tasks: { ...READ.tasks, items: [linked] } });
    const skies: Snapshot[] = [];
    const stream = openStream({ snapshot: (sky) => void skies.push(sky), live: () => {} }, s.post, undefined, "kanban");
    await vi.advanceTimersByTimeAsync(0);
    s.push("health", HEALTH);
    await vi.advanceTimersByTimeAsync(0);
    const card = skies
      .at(-1)!
      .flows.find((f) => f.name === "board")!
      .agents.find((a) => a.id === "TASK-1")!;
    expect([card.milestone, card.dependencies]).toEqual(["m-1", ["TASK-5", "TASK-6#2", "TASK-7"]]);
    expect(card.incident_parks).toEqual([{ id: "TASK-7", source: "incident.ci.wedged" }]);
    stream.close();
  });

  const settle = () => vi.advanceTimersByTimeAsync(0);

  it("reads the Board's lists again on a switch between the Kanban and the Star Map", async () => {
    const s = server({ ...READ, tasks: { ...READ.tasks, machineTasks: undefined as never } });
    const skies: Snapshot[] = [];
    const stream = openStream({ snapshot: (sky) => void skies.push(sky), live: () => {} }, s.post, undefined, "kanban");
    await settle();
    s.push("health", HEALTH);
    await settle();
    expect([s.reads(), s.seen.includes("tasks"), s.operations]).toEqual([1, true, []]);
    expect(lanes(skies.at(-1)!)).toEqual(["TASK-1:ready"]);

    stream.view("star-map");
    await settle();
    // each view reads the Board for itself
    expect(s.models).toEqual(["/api/v1/board", "/api/v1/board"]);
    expect(lanes(skies.at(-1)!)).toEqual(["TASK-1:ready"]);
    stream.close();
  });
  const open = async (
    read = READ,
    handlers: Partial<Parameters<typeof openStream>[0]> = {},
    view: Parameters<typeof openStream>[3] = "star-map",
  ) => {
    const s = server(read);
    const skies: Snapshot[] = [];
    const stream = openStream(
      { snapshot: (sky) => void skies.push(sky), live: () => {}, ...handlers },
      s.post,
      undefined,
      view,
    );
    await settle();
    return { s, skies, stream, last: () => skies.at(-1)! };
  };
  const health = (over: Partial<typeof HEALTH> = {}, ready = true) => ({
    ...HEALTH,
    components: [{ name: "board", ready, detail: "" }],
    ...over,
  });

  describe("what each view needs", () => {
    const followed = (s: ReturnType<typeof server>) => [JOBS_READ, "jobs"].map((q) => s.seen.includes(q));

    it("reads no jobs for the Kanban's view", async () => {
      const { s, last, stream } = await open(READ, {}, "kanban");

      expect([followed(s), last().jobsRead]).toEqual([[false, false], false]);
      stream.close();
    });

    it("reads the jobs once, and follows them, when the Jobs view is selected after the Kanban's read", async () => {
      const { s, last, stream } = await open(READ, {}, "kanban");
      s.push("health", HEALTH);
      await settle();

      stream.wantJobs();
      stream.wantJobs();
      await settle();

      expect([s.seen.filter((q) => q === JOBS_READ).length, s.seen.includes("jobs"), last().jobsRead]).toEqual([
        1,
        true,
        true,
      ]);
      stream.close();
    });

    it("reads the In Progress level once when the level is asked for, and again on the connection that follows a drop", async () => {
      const { s, last, stream } = await open(PHASED);
      s.push("health", HEALTH);
      await settle();
      expect([last().progress ?? null, s.seen.includes(TRACE)]).toEqual([null, false]);

      stream.wantProgress();
      stream.wantProgress();
      await settle();
      expect([last().progress, s.seen.filter((q) => q === TRACE).length]).toEqual([LEVEL, 1]);

      s.end("health");
      await vi.advanceTimersByTimeAsync(RETRY_CAP_MS);
      s.push("health", HEALTH);
      await settle();
      expect([last().progress, s.seen.filter((q) => q === TRACE).length]).toEqual([LEVEL, 2]);
      stream.close();
    });

    it("reads the screens of a machine once when its level is asked for, and again after a drop, which leaves them drawn", async () => {
      const { s, last, stream } = await open(PHASED);
      s.push("health", HEALTH);
      await settle();
      const reads = () =>
        ["in-progress", "qa"].map((m) => s.seen.filter((q) => q === `/api/v1/machines/${m}/drawing`).length);
      const before = reads();
      expect(last().suns).toEqual({});

      stream.wantSuns("in-progress");
      stream.wantSuns("qa");
      stream.wantSuns("qa");
      await settle();
      const screens = { "in-progress": [], qa: STEPS };
      expect([last().suns, reads()]).toEqual([screens, before.map((n) => n + 1)]);

      s.end("health");
      await vi.advanceTimersByTimeAsync(RETRY_CAP_MS);
      expect(last().suns).toEqual(screens);
      s.push("health", HEALTH);
      await settle();
      expect([last().suns, reads()]).toEqual([screens, before.map((n) => n + 2)]);
      stream.close();
    });

    it("drops the connection and reads the board again when the In Progress level's answer is not JSON", async () => {
      const { s, last, stream } = await open(PHASED);
      s.push("health", HEALTH);
      await settle();

      s.control.badProgress = true;
      stream.wantProgress();
      await settle();
      s.control.badProgress = false;
      await vi.advanceTimersByTimeAsync(RETRY_CAP_MS);
      s.push("health", HEALTH);
      await settle();

      expect([s.reads() > 1, last().progress]).toEqual([true, LEVEL]);
      stream.close();
    });

    it("draws each working Task's phase, when it last moved there and the machine it runs from its rows, none of them listed", async () => {
      const row = (machine: string, at: string, active: number) => ({
        machine,
        id: "TASK-1",
        task: "TASK-1",
        title: "TASK-1",
        model: "",
        state: at,
        steps: 1,
        active,
        trail: [],
      });
      const { last, stream } = await open({
        ...PHASED,
        tasks: { ...PHASED.tasks, machineTasks: [row("in-progress", "qa", 1), row("qa", "code", 2)] as never },
      });

      const cards = last().flows.find((f) => f.name === "board")!.agents;

      expect(cards.map((c) => [c.id, c.stored, c.skill?.name])).toEqual([
        ["TASK-1", { phase: said("qa"), phaseActive: 2, phaseEntered: 1 }, "qa"],
        ["TASK-2", undefined, undefined],
      ]);
      stream.close();
    });

    it("reads the In Progress level again on a qa step or a phase change, never on another machine's step, and not before it is asked for", async () => {
      const { s, last, stream } = await open(PHASED);
      s.push("health", HEALTH);
      const reads = () => s.seen.filter((q) => q === TRACE).length;
      const step = (machine: string, position: number) => ({
        position,
        id: "TASK-1",
        card: null,
        event: { id: `e${position}`, machine, event: "ROUND_STARTED", actor: "agent", from: "a", to: "b", at: 5 },
      });
      // the in-progress machine's step is what says a Task's phase: no card does
      const phased = (phase: string, position: number) => ({
        position,
        id: "TASK-2",
        card: null,
        event: {
          id: `e${position}`,
          machine: "in-progress",
          event: "PHASED",
          actor: "agent",
          from: "build",
          to: phase,
          at: position,
        },
      });

      s.push("tasks", step("qa", 8));
      await settle();
      expect(reads()).toBe(0);

      stream.wantProgress();
      await settle();
      expect(reads()).toBe(1);
      s.push("tasks", step("harness", 9));
      await settle();
      expect(reads()).toBe(1);

      s.push("tasks", step("qa", 10));
      await settle();
      expect(reads()).toBe(2);

      s.push("tasks", phased("qa", 11));
      await settle();
      s.push("tasks", phased("qa", 12));
      await settle();
      // TASK-2 has moved into the qa phase, with no lens run yet: its rows are read, and TASK-1's are not read again
      expect([reads(), s.seen.filter((q) => q === traceOf("qa", "TASK-2")).length]).toEqual([2, 1]);
      expect(last().progress).toEqual({
        ...LEVEL,
        tasks: [LEVEL.tasks[0], { ...LEVEL.tasks[1], phase: said("qa"), lenses: LEVEL.tasks[0]!.lenses }],
      });
      stream.close();
    });

    const ROWS_READ = /^\/api\/(v1\/)?machines\/[^/]+\/history/;
    /** The machine whose ledger the read `url` asks for: what moved on it since an instant. */
    const ledgerOf = (url: string) => /machines\/([^/]+)\/history\?pageSize=500&filter=occurredOn/.exec(url)?.[1];
    const machineRow = (id: string, at: string) => ({
      machine: "build",
      id,
      task: id,
      title: id,
      model: "",
      state: at,
      steps: 7,
      active: 106,
    });
    const RAN = {
      ...BUILT,
      tasks: { ...BUILT.tasks, machineTasks: [machineRow("TASK-1", "s6"), machineRow("run-1", "s2")] as never },
    };
    const built = (sky: Snapshot) => sky.flows.find((f) => f.name === "build")!.agents.map((a) => a.id);

    it("reads the open Tasks' rows alone first, then the rows of the machines a level asks for, each once, again after a drop", async () => {
      const { s, last, stream } = await open(RAN);
      s.push("health", HEALTH);
      await settle();
      expect([built(last()), s.seen.filter((q) => ROWS_READ.test(q))]).toEqual([["TASK-1"], [OPEN]]);

      stream.wantRows(["build", "harness"]);
      stream.wantRows(["build"]);
      await settle();
      const ledgers = () => s.seen.flatMap((q) => ledgerOf(q) ?? []);
      expect([built(last()), ledgers()]).toEqual([
        ["TASK-1", "run-1"],
        ["build", "harness"],
      ]);

      s.end("health");
      await vi.advanceTimersByTimeAsync(RETRY_CAP_MS);
      s.push("health", HEALTH);
      await settle();
      expect([built(last()), ledgers().length]).toEqual([["TASK-1", "run-1"], 4]);
      stream.close();
    });

    it("names the Done cards to a level's read, and no settled Task: none is drawn there", async () => {
      const settled = {
        id: "TASK-2",
        state: "done",
        at: 200,
        created: 100,
        title: "TASK-2",
        model: null,
        effort: null,
      };
      const items = [task("TASK-1", "done"), task("TASK-3", "ready")];
      const { s, stream } = await open({
        ...FINISHING,
        tasks: { ...READ.tasks, items, settled: [{ ...settled, milestone: "", labels: [] }] as never },
      });
      s.push("health", HEALTH);
      await settle();

      stream.wantRows(["build"]);
      await settle();

      const named = s.seen.filter((q) => q.includes("machines/build/history") && q.includes("taskId"));
      expect(named).toEqual([
        "/api/v1/machines/build/history?pageSize=500&filter=taskId%3DTASK-1%20AND%20latest%3Dtrue",
      ]);
      stream.close();
    });

    it("keeps a traced Task's steps and their count when its level's rows land after", async () => {
      const { s, last, stream } = await open(RAN);
      s.push("health", HEALTH);
      await settle();
      stream.wantTrace("TASK-1", "build");
      await settle();
      stream.wantRows(["build"]);
      await settle();

      const row = last()
        .flows.find((f) => f.name === "build")!
        .agents.find((a) => a.id === "TASK-1")!;
      expect([row.steps, row.trail!.length]).toEqual([7, 7]);
      stream.close();
    });

    it("keeps the count a trail read brings over a row newer than it", async () => {
      const newer = { machine: "build", id: "TASK-1", task: "TASK-1", state: "s7", active: 107 };
      const { s, last, stream } = await open({ ...BUILT, tasks: { ...BUILT.tasks, machineTasks: [newer] as never } });
      s.push("health", HEALTH);
      await settle();
      stream.wantTrace("TASK-1", "build");
      await settle();

      const row = last().flows.find((f) => f.name === "build")!.agents[0]!;
      expect([row.state, row.steps, row.trail!.length]).toEqual(["s7", 7, 7]);
      stream.close();
    });

    const E7 = { state: "s7", event: "E7", at: 107 };
    it.each([
      ["its whole trail", [...ROWS[0]!.trail, E7], 8],
      ["its newest step alone, as a machine with no history answers", [E7], 1],
    ])("reads a traced Task again when its level's rows land past it, and takes %s", async (_, trail, steps) => {
      const s = server(BUILT);
      const newer = { ...ROWS[0]!, state: "s7", active: 107, from: "s6", trail: [] };
      let traces = 0;
      const post = async (url: string, init?: RequestInit) => {
        if (ledgerOf(url)) return Response.json(spelled(v1History([newer])));
        if (url !== traceOf("build")) return s.post(url, init);
        const read = ++traces > 1 ? { ...newer, trail } : ROWS[0]!;
        return Response.json(spelled(v1History([read], true)));
      };
      const skies: Snapshot[] = [];
      const stream = openStream(
        { snapshot: (sky) => void skies.push(sky), live: () => {} },
        post,
        undefined,
        "star-map",
      );
      await settle();
      s.push("health", HEALTH);
      await settle();
      stream.wantTrace("TASK-1", "build");
      await settle();
      stream.wantRows(["build"]);
      await settle();

      const row = skies
        .at(-1)!
        .flows.find((f) => f.name === "build")!
        .agents.find((a) => a.id === "TASK-1")!;
      expect([traces, row.steps, row.trail!.length, row.trail!.at(-1)!.event]).toEqual([2, steps, 8, "E7"]);
      stream.close();
    });

    it("reads a reopened Task's every machine again, once, when two machines' rows land past what it brought", async () => {
      const names = ["build", "gate"];
      const settled = {
        id: "TASK-2",
        state: "done",
        at: 300,
        created: 100,
        title: "TASK-2",
        milestone: "",
        labels: [],
      };
      const machines = [...BUILT.board.machines, { ...MACHINE, name: "gate" }];
      const s = server({
        ...FINISHING,
        board: { ...FINISHING.board, machines },
        tasks: { ...READ.tasks, settled: [settled] as never },
      });
      const first = names.map((machine) => ({ ...ROWS[0]!, machine, id: "TASK-2", task: "TASK-2" }));
      const newer = first.map((row) => ({ ...row, state: "s7", active: 107, from: "s6", trail: [] }));
      let traces = 0;
      const post = async (url: string, init?: RequestInit) => {
        const asked = ledgerOf(url);
        if (asked) return Response.json(spelled(v1History(newer.filter((row) => row.machine === asked))));
        if (url !== traceOf("-", "TASK-2")) return s.post(url, init);
        const read = ++traces > 1 ? newer.map((row) => ({ ...row, trail: [...ROWS[0]!.trail, E7] })) : first;
        return Response.json(spelled(v1History(read, true)));
      };
      const skies: Snapshot[] = [];
      const stream = openStream(
        { snapshot: (sky) => void skies.push(sky), live: () => {} },
        post,
        undefined,
        "star-map",
      );
      await settle();
      s.push("health", HEALTH);
      await settle();
      s.push("tasks", changed("TASK-2", {}));
      await settle();
      stream.wantRows(names);
      await settle();

      const counts = names.map(
        (name) =>
          skies
            .at(-1)!
            .flows.find((f) => f.name === name)!
            .agents.find((a) => a.id === "TASK-2")!.steps,
      );
      expect([traces, counts]).toEqual([2, [8, 8]]);
      stream.close();
    });

    it("reads no machine's whole rows for the Kanban's view", async () => {
      const { s, stream } = await open(RAN, {}, "kanban");
      s.push("health", HEALTH);
      await settle();

      stream.wantRows(["build"]);
      await settle();

      expect(s.seen.filter((q) => ROWS_READ.test(q) && q.startsWith("/api/v1/") && q !== OPEN)).toEqual([]);
      stream.close();
    });

    it("reads the rows of a Task that was not open at the first read once it is", async () => {
      const settled = {
        id: "TASK-2",
        state: "done",
        at: 300,
        created: 100,
        title: "TASK-2",
        model: null,
        effort: null,
        milestone: "",
        labels: [],
      };
      const { s, stream } = await open({ ...FINISHING, tasks: { ...READ.tasks, settled: [settled] as never } });
      s.push("health", HEALTH);
      await settle();
      const reads = () => s.seen.filter((q) => q === traceOf("-", "TASK-2")).length;
      expect(reads()).toBe(0);

      s.push("tasks", { position: 8, id: "TASK-2", event: null, card: summary(task("TASK-2", "ready")) });
      await settle();
      s.push("tasks", { position: 9, id: "TASK-1", event: null, card: summary(task("TASK-1", "done")) });
      await settle();

      expect([reads(), s.seen.filter((q) => q === traceOf("-")).length]).toEqual([1, 0]);
      stream.close();
    });

    it("reads the board, the machine rows and a trace for the Star Map's first load, its In Progress level, a hover and a change", async () => {
      const { s, stream } = await open(PHASED);
      s.push("health", HEALTH);
      await settle();
      stream.wantProgress();
      stream.wantTrace("TASK-1", "board");
      await settle();
      s.push("tasks", {
        position: 8,
        id: "TASK-1",
        card: null,
        event: { machine: "qa", event: "ROUND_STARTED", from: "ux", to: "ux", at: 5 },
      });
      await settle();

      expect(s.seen).toEqual(expect.arrayContaining(["read", OPEN, TRACE]));
      stream.close();
    });

    it("lists the Tasks finished and archived in the last day, by completedOn and archivedOn", async () => {
      vi.setSystemTime(new Date("2026-12-19T12:00:00Z"));
      const gone = {
        id: "TASK-2",
        state: "done",
        at: Date.now() / 1000 - 60,
        created: "1970-01-01T00:01:40.000000Z",
        title: "Shipped",
        model: "p",
        labels: [],
        milestone: "",
      };
      const s = server({ ...ARCHIVING, tasks: { ...READ.tasks, settled: [gone] as never } });
      const asked: string[] = [];
      const skies: Snapshot[] = [];
      const stream = openStream(
        { snapshot: (sky) => void skies.push(sky), live: () => {} },
        (url, init) => (asked.push(url), s.post(url, init)),
        undefined,
        "star-map",
      );
      await settle();

      const since = "2026-12-18T12:00:00.000Z";
      expect(asked.filter((url) => url.startsWith("/api/v1/tasks?"))).toEqual([
        "/api/v1/tasks?pageSize=250&filter=ended%3Dfalse",
        `/api/v1/tasks?pageSize=250&filter=${encodeURIComponent(`completedOn >= "${since}"`)}`,
        `/api/v1/tasks?pageSize=250&filter=${encodeURIComponent(`archivedOn >= "${since}"`)}`,
      ]);
      expect(Object.keys(skies.at(-1)!.settled)).toEqual(["TASK-2"]);
      // a task made and finished today stays one of the day's arrivals after a reload
      expect(skies.at(-1)!.settled["TASK-2"]!.created).toBe(100);
      stream.close();
    });

    describe("the tasks archived today", () => {
      /** What the Archived star draws of the newest sky, on the Board and on its own level: its dots and its counts. */
      const drawn = (sky: Snapshot) => {
        const S = merge(laidOut({ ...sky, layout: undefined })),
          id = sky.roles!.final!,
          ctx = { S, moves: new Moves(), W: 1920, H: 1080, T: sky.now };
        const board = build(ctx, { kind: "board" }),
          level = build(ctx, { kind: "state", id });
        const star = board.galaxies[id];
        const dots = (tasks: typeof board.tasks) => tasks.map((k) => `${k.id}:${lower(k.model)}`).sort();
        return {
          board: dots(board.tasks.filter((k) => k.host === star)),
          level: dots(level.tasks),
          counts: [star.n, star.today, level.sun!.n, level.sun!.today],
        };
      };
      const opened = async (tasks: Partial<typeof READ.tasks>) => {
        vi.setSystemTime(new Date(2026, 11, 19, 12));
        const s = server({ ...ARCHIVING, tasks: { ...READ.tasks, ...tasks } });
        const skies: Snapshot[] = [];
        const stream = openStream(
          { snapshot: (sky) => void skies.push(sky), live: () => {} },
          s.post,
          undefined,
          "star-map",
        );
        await settle();
        s.push("health", HEALTH);
        await settle();
        return { s, stream, last: () => drawn(skies.at(-1)!), sky: () => skies.at(-1)! };
      };
      const at = (day: number, hour: number) => new Date(2026, 11, day, hour).getTime() / 1000;

      it("are the dots of the Archived star, leaving out one archived before midnight and a Done one", async () => {
        const { stream, last } = await opened({
          items: [{ ...task("TASK-1", "done"), entered: at(19, 9) }],
          archived: [
            { id: "TASK-2", archiveTime: at(19, 1), model: "deep" },
            { id: "TASK-3", archiveTime: at(19, 11), model: "standard" },
            { id: "TASK-4", archiveTime: at(18, 23) },
          ],
        });

        const dots = ["TASK-2:deep", "TASK-3:standard"];
        expect(last()).toEqual({ board: dots, level: dots, counts: [2, 2, 2, 2] });
        stream.close();
      });

      it("gain a dot when a task is archived and lose it when it is restored, none counted in a milestone", async () => {
        const { s, stream, last, sky } = await opened({
          items: [{ ...task("TASK-1", "ready"), model: "deep", milestone: { key: "m-1" } }],
          archived: [{ id: "TASK-2", archiveTime: at(19, 1) }],
        });

        s.push("tasks", { position: 8, id: "TASK-1", card: null, event: null });
        await settle();
        expect(last()).toEqual({
          board: ["TASK-1:deep", "TASK-2:p"],
          level: ["TASK-1:deep", "TASK-2:p"],
          counts: [2, 2, 2, 2],
        });
        expect(sky().milestone_done).toEqual({});

        s.push("tasks", changed("TASK-1", {}, 9));
        await settle();
        expect(last()).toEqual({ board: ["TASK-2:p"], level: ["TASK-2:p"], counts: [1, 1, 1, 1] });
        expect(sky().milestone_done).toEqual({});

        // a Done task that leaves the Board counts in its milestone and stays off the Archived star
        s.push("tasks", changed("TASK-1", { state: "done", milestone: { key: "m-1" } }, 10));
        s.push("tasks", { position: 11, id: "TASK-1", card: null, event: null });
        await settle();
        expect([last().board, sky().milestone_done]).toEqual([["TASK-2:p"], { "m-1": 1 }]);
        stream.close();
      });
    });

    it("reads a hovered task's trail once, and a move it makes after keeps every step", async () => {
      const { s, last, stream } = await open(BUILT);
      s.push("health", HEALTH);
      await settle();

      stream.wantTrace("TASK-1", "build");
      stream.wantTrace("TASK-1", "build");
      await settle();
      s.push("tasks", {
        position: 8,
        id: "TASK-1",
        card: null,
        event: { machine: "build", event: "E7", from: "s6", to: "s7", at: 107 },
      });
      await settle();

      const row = last().flows.find((f) => f.name === "build")!.agents[0];
      expect([row.trail?.map((t) => t.event), s.seen.filter((q) => q === traceOf("build")).length]).toEqual([
        [...ROWS[0].trail.map((t) => t.event), "E7"],
        1,
      ]);
      stream.close();
    });

    it("holds the lane a card left, from its newest Board entry and then from its own move", async () => {
      const lane = { machine: "board", id: "TASK-1", task: "TASK-1", state: "ready", from: "done", active: 200 };
      const { s, last, stream } = await open({ ...BUILT, tasks: { ...BUILT.tasks, machineTasks: [lane] as never } });
      s.push("health", HEALTH);
      await settle();
      const left = () => last().flows.find((f) => f.name === "board")!.agents[0]!.previous;
      expect(left()).toBe(said("done"));

      s.push("tasks", changed("TASK-1", { title: "Renamed" }, 8));
      await settle();
      expect(left()).toBe(said("done"));
      s.push("tasks", changed("TASK-1", { state: "done" }, 9));
      await settle();
      expect(left()).toBe(said("ready"));
      stream.close();
    });

    it("takes no lane a card left from a Board entry that stayed in its lane", async () => {
      const lane = { machine: "board", id: "TASK-1", task: "TASK-1", state: "ready", from: "ready", active: 200 };
      const { s, last, stream } = await open({ ...BUILT, tasks: { ...BUILT.tasks, machineTasks: [lane] as never } });
      s.push("health", HEALTH);
      await settle();
      expect(last().flows.find((f) => f.name === "board")!.agents[0]!.previous).toBeUndefined();
      stream.close();
    });

    it("reads each machine a hover names alone, once, and those again when the task changes lane", async () => {
      const { s, stream } = await open(BUILT);
      s.push("health", HEALTH);
      await settle();
      const asked = () => s.seen.filter((q) => q.endsWith("taskId%3DTASK-1"));

      stream.wantTrace("TASK-1", "board");
      stream.wantTrace("TASK-1", "build");
      stream.wantTrace("TASK-1", "board");
      await settle();
      expect(asked()).toEqual([traceOf("board"), traceOf("build")]);
      s.push("tasks", changed("TASK-1", { state: "done" }, 9));
      await settle();
      expect(asked().slice(2)).toEqual([traceOf("board"), traceOf("build")]);
      stream.close();
    });

    it("holds a traced task's lane path apart from its card, and reads it again when the task changes lane", async () => {
      const { s, last, stream } = await open(BUILT);
      s.push("health", HEALTH);
      await settle();
      const reads = () => s.seen.filter((q) => q === traceOf("board")).length;

      stream.wantTrace("TASK-1", "board");
      await settle();
      expect(last().lanePaths?.["TASK-1"]).toEqual(spelled(LANE_ROW).trail);
      expect(
        last()
          .flows.find((f) => f.name === "board")!
          .agents.map((a) => a.state),
      ).toEqual([said("ready")]);

      s.push("tasks", changed("TASK-1", {}));
      await settle();
      expect(reads()).toBe(1);
      s.push("tasks", changed("TASK-1", { state: "done" }, 9));
      await settle();
      expect(reads()).toBe(2);
      stream.close();
    });

    it("keeps the longer lane path when an older trace read answers last", async () => {
      const s = server(BUILT);
      const longer = { ...LANE_ROW, trail: [...LANE_ROW.trail, { state: "done", event: "to_done", at: 109 }] };
      let answer = () => {};
      const gate = new Promise<void>((go) => (answer = go));
      let traces = 0;
      const post = async (url: string, init?: RequestInit) => {
        if (url !== traceOf("board")) return s.post(url, init);
        if (++traces > 1) return Response.json(spelled(v1History([longer], true, 9)));
        await gate;
        return Response.json(spelled(v1History([LANE_ROW], true)));
      };
      const skies: Snapshot[] = [];
      const stream = openStream(
        { snapshot: (sky) => void skies.push(sky), live: () => {} },
        post,
        undefined,
        "star-map",
      );
      await settle();
      s.push("health", HEALTH);
      await settle();

      stream.wantTrace("TASK-1", "board");
      s.push("tasks", changed("TASK-1", { state: "done" }, 9));
      await settle();
      answer();
      await settle();

      expect([traces, skies.at(-1)!.lanePaths?.["TASK-1"]]).toEqual([2, spelled(longer).trail]);
      stream.close();
    });

    it("gives up on a trace read that never answers, so a later hover asks again", async () => {
      // the native timeout signal ignores the fake clock
      vi.spyOn(AbortSignal, "timeout").mockImplementation((ms) => {
        const c = new AbortController();
        setTimeout(() => c.abort(new DOMException("timed out", "TimeoutError")), ms);
        return c.signal;
      });
      const s = server(BUILT);
      let traces = 0;
      const post = (url: string, init?: RequestInit) => {
        if (url !== traceOf("board")) return s.post(url, init);
        traces++;
        return new Promise<Response>((_, fail) =>
          init?.signal?.addEventListener("abort", () => fail(init.signal?.reason)),
        );
      };
      const traceFailed = vi.fn();
      const stream = openStream({ snapshot: () => {}, live: () => {}, traceFailed }, post, undefined, "star-map");
      await settle();
      s.push("health", HEALTH);
      await settle();

      stream.wantTrace("TASK-1", "board");
      await vi.advanceTimersByTimeAsync(READ_TIMEOUT_MS);
      expect(traceFailed.mock.calls).toEqual([["TASK-1"]]);
      stream.wantTrace("TASK-1", "board");
      await settle();

      expect(traces).toBe(2);
      stream.close();
    });

    it("reads the In Progress level again on a step of the round machine, whatever its name", async () => {
      const [board, level, round] = PHASED.board.machines;
      const renamed = {
        ...level!,
        record: {
          ...(level as unknown as { record: object }).record,
          children: [{ machine: "critique", state: "qa" }],
        },
      };
      const { s, stream } = await open({
        ...PHASED,
        board: { ...PHASED.board, machines: [board!, renamed, { ...round!, name: "critique" }] },
      } as typeof PHASED);
      s.push("health", HEALTH);
      await settle();
      const reads = () => s.seen.filter((q) => q === traceOf("critique")).length;
      stream.wantProgress();
      await settle();
      expect(reads()).toBe(1);

      s.push("tasks", {
        position: 8,
        id: "TASK-1",
        card: null,
        event: { id: "e8", machine: "critique", event: "ROUND_STARTED", actor: "agent", from: "a", to: "b", at: 5 },
      });
      await settle();

      expect(reads()).toBe(2);
      stream.close();
    });

    it("keeps the whole trail a trace read brings after a newer move landed", async () => {
      const s = server(BUILT);
      let answer = () => {};
      const gate = new Promise<void>((go) => (answer = go));
      const post = async (url: string, init?: RequestInit) => {
        if (url === traceOf("build")) await gate;
        return s.post(url, init);
      };
      const skies: Snapshot[] = [];
      const stream = openStream(
        { snapshot: (sky) => void skies.push(sky), live: () => {} },
        post,
        undefined,
        "star-map",
      );
      await settle();
      s.push("health", HEALTH);
      await settle();

      stream.wantTrace("TASK-1", "build");
      s.push("tasks", {
        position: 8,
        id: "TASK-1",
        card: null,
        event: { machine: "build", event: "E7", from: "s6", to: "s7", at: 107 },
      });
      await settle();
      answer();
      await settle();

      const row = skies.at(-1)!.flows.find((f) => f.name === "build")!.agents[0];
      expect([row.state, row.trail?.map((t) => t.event)]).toEqual([
        said("s7"),
        [...ROWS[0].trail.map((t) => t.event), "E7"],
      ]);
      stream.close();
    });

    it("keeps the jobs read across a switch from the Star Map's view to the Kanban's once asked", async () => {
      const { s, stream } = await open(READ, {}, "kanban");
      stream.wantJobs();
      await settle();
      s.seen.length = 0;

      stream.view("kanban");
      stream.view("star-map");
      await settle();
      s.seen.length = 0;
      stream.view("kanban");
      await settle();

      expect(followed(s)).toEqual([true, true]);
      stream.close();
    });
  });

  describe("its link", () => {
    it("stays live through a reload's hand-over: announced or not, a drop back to the server's whole Board within GRACE_MS is never said", async () => {
      for (const restarting of [true, false]) {
        const links: string[] = [];
        const { s, skies, stream } = await open(READ, { link: (l) => void links.push(l) });
        s.push("health", health());
        await settle();
        const before = skies.length;

        s.push("health", health({ restarting }));
        await settle();
        s.end("health");
        await settle();
        s.push("health", health({}, false)); // the new server, still reading its board
        await settle();
        s.push("health", health());
        await vi.advanceTimersByTimeAsync(LOST_MS);

        expect([restarting, links, skies.length]).toEqual([restarting, ["live"], before + 1]);
        stream.close();
      }
    });

    it("is live from the first health event, and any of its streams ending drops the connection, which reads the board and jobs again at once", async () => {
      for (const field of ["health", "tasks", "jobs"]) {
        const links: string[] = [];
        const { s, stream } = await open(READ, { link: (l) => void links.push(l) });
        s.push("health", health());
        await settle();
        expect(links).toEqual(["live"]);

        s.end(field);
        await vi.advanceTimersByTimeAsync(GRACE_MS);

        // the jobs are read anew, never followed on from the old position, so a change dropped on the way is in the read
        expect([field, s.reads(), s.jobSignals.length, links]).toEqual([field, 2, 2, ["live", "retrying"]]);
        stream.close();
      }
    });

    it("holds the Board it drew through a drop as stale, until the server's whole one is handed over", async () => {
      const links: string[] = [];
      const { s, skies, stream } = await open(READ, { link: (l) => void links.push(l) });
      s.push("health", health());
      await settle();
      s.end("jobs");
      await settle();
      const before = skies.length;

      s.push("health", health({}, false));
      await vi.advanceTimersByTimeAsync(GRACE_MS);
      expect([links, skies.length]).toEqual([["live", "stale"], before]);

      s.push("health", health());
      await settle();
      expect([links, skies.length, skies.at(-1)!.reading]).toEqual([["live", "stale", "live"], before + 1, false]);
      stream.close();
    });

    it.each(["star-map", "kanban"] as const)(
      "holds the %s's first draw through a drop ahead of the whole read, not a reading server's partial one",
      async (view) => {
        const s = server();
        const links: string[] = [],
          skies: Snapshot[] = [];
        let fail: ((why: Error) => void) | undefined;
        // a read behind the view's first draw
        const behind = view === "kanban" ? "/api/v1/machines/-/history" : "completedOn";
        const stream = openStream(
          { snapshot: (sky) => void skies.push(sky), live: () => {}, link: (l) => void links.push(l) },
          (url, init) =>
            !fail && url.includes(behind) ? new Promise<Response>((_, no) => (fail = no)) : s.post(url, init),
          undefined,
          view,
        );
        await settle();
        s.push("health", health());
        await settle();
        const drawn = skies.length;
        fail!(new Error("dropped"));
        await settle();

        s.push("health", health({}, false));
        await vi.advanceTimersByTimeAsync(GRACE_MS);

        expect([drawn, skies.length, links]).toEqual([1, 1, ["live", "stale"]]);
        stream.close();
      },
    );

    it("backs off while the server stays away, says offline once it has been gone for LOST_MS, and reconnects when it returns", async () => {
      const links: string[] = [];
      const { s, stream } = await open(READ, { link: (l) => void links.push(l) });
      s.push("health", health());
      await settle();
      s.control.down = true;
      s.end("health");
      await vi.advanceTimersByTimeAsync(LOST_MS + 1);
      expect(links).toEqual(["live", "retrying", "offline"]);

      s.control.down = false;
      await vi.advanceTimersByTimeAsync(RETRY_CAP_MS);
      s.push("health", health());
      await settle();

      expect(links).toEqual(["live", "retrying", "offline", "stale", "live"]);
      stream.close();
    });

    it("drops a connection whose streams go QUIET_MS without a byte and reads the board again, while pinging streams stay live", async () => {
      const links: string[] = [];
      const { s, stream } = await open(READ, { link: (l) => void links.push(l) });
      s.push("health", health());
      await settle();
      await vi.advanceTimersByTimeAsync(10 * QUIET_MS);
      expect([s.reads(), links]).toEqual([1, ["live"]]);

      s.control.silent = true;
      await vi.advanceTimersByTimeAsync(QUIET_MS + GRACE_MS);

      expect([s.reads(), links]).toEqual([2, ["live", "retrying"]]);
      stream.close();
    });

    it("drops a reconnect whose subscriptions never answer once QUIET_MS pass, and reads the board again", async () => {
      const links: string[] = [];
      const { s, stream } = await open(READ, { link: (l) => void links.push(l) });
      s.push("health", health());
      await settle();
      s.control.stall = true;
      s.end("tasks");
      await settle();
      expect(s.reads()).toBe(2);

      await vi.advanceTimersByTimeAsync(QUIET_MS + RETRY_CAP_MS);

      expect([s.reads(), links]).toEqual([3, ["live", "retrying", "offline"]]); // down past LOST_MS by then
      stream.close();
    });

    it("says restarting from the server's announcement, and through the drop that follows", async () => {
      const links: string[] = [];
      const { s, stream } = await open(READ, { link: (l) => void links.push(l) });
      s.push("health", health());
      s.push("health", health({ restarting: true }));
      await settle();
      s.end("health");
      await vi.advanceTimersByTimeAsync(GRACE_MS - 100);
      expect(links).toEqual(["live"]);
      await vi.advanceTimersByTimeAsync(100);

      expect(links).toEqual(["live", "restarting"]);
      stream.close();
    });

    it("reads again at once, with no wait, when the server no longer holds the position a subscription asked from", async () => {
      const links: string[] = [];
      const { s, stream } = await open(READ, { link: (l) => void links.push(l) });
      s.push("health", health());
      await settle();
      s.gone.add("tasks");
      s.end("jobs");
      await vi.advanceTimersByTimeAsync(GRACE_MS);

      expect([s.reads(), links]).toEqual([3, ["live", "retrying"]]);
      stream.close();
    });

    it("keeps backing off while the server answers its health but never its board, resetting only once a whole read succeeds", async () => {
      const s = server();
      s.control.failRead = true;
      const stream = openStream({ snapshot: () => {}, live: () => {} }, s.post);
      await settle();
      for (const reads of [2, 2]) {
        s.push("health", health());
        await settle();
        s.release();
        await settle();
        expect(s.reads()).toBe(reads);
      }

      await vi.advanceTimersByTimeAsync(250);
      expect(s.reads()).toBe(3);
      stream.close();
    });

    it("does not hand over the Board it held before a drop as the new connection's, when that connection's health arrives ahead of its read", async () => {
      const links: string[] = [];
      const { s, skies, stream } = await open(READ, { link: (l) => void links.push(l) });
      s.push("health", health());
      await settle();
      s.control.hold = true;
      s.end("jobs");
      await settle();
      const before = skies.length;

      s.push("health", health());
      await vi.advanceTimersByTimeAsync(GRACE_MS);
      expect([links, skies.length]).toEqual([["live", "stale"], before]);

      s.control.hold = false;
      s.release();
      await settle();
      // the new connection's whole Board alone: the drawn map takes no first picture
      expect([links, skies.length]).toEqual([["live", "stale", "live"], before + 1]);
      stream.close();
    });

    it("gives up on a board read the server never answers, and reads again", async () => {
      const timeouts: AbortController[] = [];
      vi.spyOn(AbortSignal, "timeout").mockImplementation(() => {
        const timer = new AbortController();
        timeouts.push(timer);
        return timer.signal;
      });
      const s = server();
      s.control.hang = true;
      const stream = openStream({ snapshot: () => {}, live: () => {} }, s.post);
      await settle();
      expect(s.reads()).toBe(1);

      timeouts[0]?.abort(new DOMException("timed out", "TimeoutError"));
      await settle();

      expect(s.reads()).toBe(2);
      stream.close();
    });

    it("retries a jobs read that stalls on its own, keeping the tasks read it already has", async () => {
      const timeouts: AbortController[] = [];
      vi.spyOn(AbortSignal, "timeout").mockImplementation(() => {
        const timer = new AbortController();
        timeouts.push(timer);
        return timer.signal;
      });
      const s = server();
      s.control.hangJobs = true;
      const skies: Snapshot[] = [];
      const stream = openStream(
        { snapshot: (sky) => void skies.push(sky), live: () => {} },
        s.post,
        undefined,
        "star-map",
      );
      await settle();
      s.push("health", HEALTH);
      await settle();
      // the map is drawn, and the Board behind it waits on the jobs
      expect([s.reads(), skies.map((k) => k.jobsRead)]).toEqual([1, [false]]);
      const jobsTimer = () => timeouts.find((t) => t.signal === s.jobSignals.at(-1));

      s.control.hangJobs = false;
      jobsTimer()!.abort(new DOMException("timed out", "TimeoutError"));
      await vi.advanceTimersByTimeAsync(RETRY_CAP_MS);

      expect([s.reads(), lanes(skies.at(-1)!)]).toEqual([1, ["TASK-1:ready"]]);
      stream.close();
    });

    it("drops the connection and reads the board again when the jobs read keeps failing", async () => {
      const timeouts: AbortController[] = [];
      vi.spyOn(AbortSignal, "timeout").mockImplementation(() => {
        const timer = new AbortController();
        timeouts.push(timer);
        return timer.signal;
      });
      const s = server();
      s.control.hangJobs = true;
      const links: string[] = [];
      const stream = openStream(
        { snapshot: () => {}, live: () => {}, link: (l) => void links.push(l) },
        s.post,
        undefined,
        "star-map",
      );
      await settle();
      s.push("health", HEALTH);
      await settle();
      const jobsTimer = () => timeouts.find((t) => t.signal === s.jobSignals.at(-1))!;
      jobsTimer().abort(new DOMException("timed out", "TimeoutError"));
      await vi.advanceTimersByTimeAsync(RETRY_CAP_MS);
      jobsTimer().abort(new DOMException("timed out", "TimeoutError"));
      await vi.advanceTimersByTimeAsync(GRACE_MS);

      expect([s.reads(), links.at(-1)]).toEqual([2, "retrying"]);
      stream.close();
    });
  });

  describe("the Star Map's first draw", () => {
    const finished = { id: "TASK-2", state: "done", at: Date.now() / 1000 - 60, created: 100 };
    const ended = { ...FINISHING, tasks: { ...READ.tasks, settled: [finished] as never } };

    it("draws the open tasks before the finished ones arrive, sends each read once and waits on at most three", async () => {
      const s = server(ended);
      const sent: string[] = [],
        answered: string[] = [],
        unanswered: [url: string, answer: () => void][] = [];
      let most = 0;
      const fetcher = (url: string, init: RequestInit) => {
        if (new Headers(init.headers).get("accept") === "text/event-stream") return s.post(url, init);
        sent.push(url);
        return new Promise<Response>((answer, fail) => {
          unanswered.push([url, () => (answered.push(url), void s.post(url, init).then(answer, fail))]);
          most = Math.max(most, unanswered.length);
        });
      };
      vi.stubGlobal("fetch", fetcher);
      // the page as it loads: index.html's head sends the first reads ahead of the bundle
      vi.stubGlobal("__earlyRead", headRead("?view=star-map", ended, fetcher));
      const skies: [sky: Snapshot, after: string[]][] = [];
      const stream = openStream({ snapshot: (sky) => void skies.push([sky, [...answered]]), live: () => {} });
      await settle();
      while (unanswered.length) {
        unanswered.shift()![1]();
        await settle();
      }

      const [[first, before], [whole]] = [skies[0]!, skies.at(-1)!];
      expect([lanes(first), Object.keys(first.settled)]).toEqual([["TASK-1:ready"], []]);
      expect(before.toSorted()).toEqual(
        [
          OPEN_LIST,
          OPEN,
          "/api/v1/board",
          "/api/v1/machines?view=FULL&pageSize=25",
          "/api/v1/machines/board/drawing",
        ].toSorted(),
      );
      expect(Object.keys(whole.settled)).toEqual(["TASK-2"]);
      expect(sent).toHaveLength(new Set(sent).size);
      // the finished tasks' lists are sent ahead of the jobs and the milestones
      const at = (start: string) => sent.findIndex((url) => url.startsWith(start));
      expect(at("/api/v1/tasks?pageSize=250&filter=completedOn")).toBeLessThan(at(JOBS_READ));
      expect(at("/api/v1/tasks?pageSize=250&filter=archivedOn")).toBeLessThan(at("/api/v1/milestones"));
      expect(most).toBe(3);
      stream.close();
    });

    it("keeps the drawn map through a reconnect until the whole read is in, never the open tasks alone", async () => {
      const s = server(ended);
      const skies: Snapshot[] = [];
      let lists = true;
      const held: (() => void)[] = [];
      const stream = openStream({ snapshot: (sky) => void skies.push(sky), live: () => {} }, async (url, init) => {
        if (!lists && url.includes("completedOn")) await new Promise<void>((go) => held.push(go));
        return s.post(url, init);
      });
      await settle();
      s.push("health", health());
      await settle();
      const drawn = skies.length;
      lists = false;
      s.end("jobs");
      await settle();
      s.push("health", health());
      await settle();
      expect(skies).toHaveLength(drawn);

      held.forEach((go) => go());
      await settle();
      expect(skies.slice(drawn).map((sky) => Object.keys(sky.settled))).toEqual([["TASK-2"]]);
      stream.close();
    });

    it("reads a trail the first picture asks for, before the connection can read one", async () => {
      const s = server();
      let ask = true;
      const stream: ReturnType<typeof openStream> = openStream(
        {
          snapshot: () => {
            if (!ask) return;
            ask = false;
            stream.wantTrace("TASK-1", "board");
          },
          live: () => {},
        },
        s.post,
      );
      await settle();

      expect(s.seen.filter((q) => q === traceOf("board"))).toHaveLength(1);
      stream.close();
    });
  });

  describe("its health", () => {
    it("hands the first Board over flagged reading, and again without the flag once the server's board is ready", async () => {
      const { s, skies, stream } = await open();
      // the map's own read, then the Board behind it, neither yet known to be whole
      expect(skies.map((k) => k.reading)).toEqual([true, true]);

      s.push("health", health());
      await settle();

      expect(skies.map((k) => k.reading)).toEqual([true, true, false]);
      stream.close();
    });

    it("reports a build other than the one the page opened with, once, and only after the server has read its board", async () => {
      const builds: string[] = [];
      const { s, stream } = await open(READ, { build: (b) => void builds.push(b) });
      s.push("health", health());
      s.push("health", health({ build: "b2" }, false));
      await settle();
      expect(builds).toEqual([]);

      s.push("health", health({ build: "b2" }));
      s.push("health", health({ build: "b2" }));
      await settle();

      expect(builds).toEqual(["b2"]);
      stream.close();
    });

    it("hands over the clock offset its `at` gives, each time it says", async () => {
      const skews: number[] = [];
      const { s, stream } = await open(READ, { clock: (k) => void skews.push(k) });

      s.push("health", health({ at: Date.now() / 1000 + 100 }));
      await settle();
      s.push("health", health({ at: Date.now() / 1000 - 5 }));
      await settle();

      expect(skews).toEqual([100, -5]);
      stream.close();
    });
  });

  describe("its changes", () => {
    const gone = (id: string, position = 8) => ({ position, id, card: null, event: null });
    const shown = async () => {
      const it = await open();
      it.s.push("health", health());
      await settle();
      return it;
    };

    it("drops a task the board no longer holds, and counts one that settles in the final lane as completed in its milestone", async () => {
      const { s, last, stream } = await shown();

      s.push("tasks", gone("TASK-1"));
      s.push("tasks", gone("TASK-1"));
      await settle();
      expect([lanes(last()), last().milestone_done]).toEqual([[], {}]);

      s.push("tasks", changed("TASK-2", { state: "done", milestone: { key: "m1" } }, 9));
      s.push("tasks", gone("TASK-2", 10));
      await settle();

      expect([lanes(last()), last().milestone_done, last().settled["TASK-2"]?.state]).toEqual([
        [],
        { m1: 1 },
        said("done"),
      ]);
      s.push("tasks", changed("TASK-2", {}, 11));
      await settle();
      expect([lanes(last()), last().milestone_done, last().settled]).toEqual([["TASK-2:ready"], { m1: 0 }, {}]);
      stream.close();
    });

    it("reads a task's pull requests off the task, and drops them with it", async () => {
      const { s, last, stream } = await shown();
      const pr = {
        repo: "o/r",
        number: 5,
        state: "OPEN",
        isDraft: false,
        checksVerdict: "passed",
        checksSettled: true,
        conflictVerdict: "mergeable",
        threads: 0,
        url: "https://github.com/o/r/pull/5",
      };

      s.push("tasks", changed("TASK-1", { prs: [pr] }));
      await settle();
      expect(last().pulls?.["TASK-1"]?.map((p) => [p.url, p.merged])).toEqual([
        ["https://github.com/o/r/pull/5", false],
      ]);

      s.push("tasks", gone("TASK-1"));
      await settle();
      expect(last().pulls).toEqual({});
      stream.close();
    });

    it("hands over a pull request whose checks change while its task's card stays as it was", async () => {
      const { s, last, skies, stream } = await shown();
      const pr = {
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
      const change = (checksVerdict: string) => changed("TASK-1", { prs: [{ ...pr, checksVerdict }] });
      s.push("tasks", change("pending"));
      await settle();
      const before = skies.length;

      s.push("tasks", change("passed"));
      await settle();

      expect([skies.length, last().pulls?.["TASK-1"]?.[0].checks]).toEqual([before + 1, "pass"]);
      stream.close();
    });

    it("carries the jobs a change names and the scheduler's error as the jobs change, and puts no run on a card", async () => {
      const { s, last, stream } = await shown();
      const run = {
        runId: "r1",
        task: "TASK-1",
        startedAt: "2026-11-25T01:00:00Z",
        status: "running",
        url: "http://t/r1",
        step: "a",
        stepStartedAt: "",
        steps: {},
      };
      const deliver = {
        name: "deliver",
        status: "running",
        runId: "",
        startedAt: "",
        finishedAt: "",
        schedule: [],
        rerun: null,
        startUrl: "",
        steps: [],
        active: [run],
        failed: [],
        closed: [],
      };
      const { model } = jobsData({ now: 1, dags: [deliver as never] });

      s.push("jobs", { position: 4, rows: model.rows, pools: [], error: "temporal down" });
      await settle();

      expect(last().flows[0].agents[0].runs).toBeUndefined();
      expect([last().dags?.map((d) => d.name), last().error]).toEqual([["deliver"], "temporal down"]);
      stream.close();
    });

    it("starts a job run and shows its row change from the jobs stream alone, with no request after the first jobs read", async () => {
      const { s, last, stream } = await shown();
      const deliver = (status: string, active: object[]) => ({
        name: "deliver",
        status,
        runId: "",
        startedAt: "",
        finishedAt: "",
        schedule: [],
        rerun: null,
        startUrl: "",
        steps: [],
        active,
        failed: [],
        closed: [],
      });
      const model = (status: string, active: object[]) => ({
        position: 4,
        rows: jobsData({ now: 1, dags: [deliver(status, active) as never] }).model.rows,
        pools: [],
        error: null,
      });
      s.push("jobs", model("succeeded", []));
      await settle();
      const requests = s.seen.length;
      expect(last().jobs?.rows.map((r) => [r.name, r.phase])).toEqual([["deliver", said("ok")]]);

      s.push(
        "jobs",
        model("running", [
          {
            runId: "r1",
            status: "running",
            startedAt: "2026-11-25T01:00:00Z",
            step: "a",
            stepStartedAt: "",
            steps: {},
          },
        ]),
      );
      await vi.advanceTimersByTimeAsync(24 * 3600 * 1000);

      expect(last().jobs?.rows.map((r) => [r.name, r.phase])).toEqual([["deliver", said("running")]]);
      expect(s.seen.length).toBe(requests);
      stream.close();
    });

    it("reads the jobs again when the server no longer holds the position the jobs stream asked from", async () => {
      const { s, stream } = await shown();
      s.gone.add("jobs");
      s.end("jobs");
      await vi.advanceTimersByTimeAsync(GRACE_MS);

      expect(s.seen.filter((q) => q === JOBS_READ).length).toBeGreaterThan(1);
      stream.close();
    });

    it("places a machine's task on that machine, replacing the place it held, and leaves the Board alone", async () => {
      const lifecycle = { ...MACHINE, name: "build", states: [state("fetch", true), state("done", false, true)] };
      const { s, last, stream } = await open({ ...READ, board: { ...READ.board, machines: [MACHINE, lifecycle] } });
      s.push("health", health());
      await settle();
      const run = (to: string, position: number) => ({
        position,
        id: "TASK-1",
        card: null,
        event: { id: `e${position}`, machine: "build", event: "STEP", actor: "agent", from: "fetch", to, at: 5 },
      });
      const agents = () =>
        last()
          .flows.find((f) => f.name === "build")!
          .agents.map((a) => `${a.id}:${lower(a.state)}`);

      s.push("tasks", run("fetch", 8));
      await settle();
      expect([agents(), lanes(last())]).toEqual([["TASK-1:fetch"], ["TASK-1:ready"]]);

      s.push("tasks", run("done", 9));
      await settle();
      expect(agents()).toEqual(["TASK-1:done"]);
      stream.close();
    });
  });
});
