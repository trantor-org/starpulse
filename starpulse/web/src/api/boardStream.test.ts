import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { GRACE_MS, LOST_MS, QUIET_MS, RETRY_CAP_MS } from "./retry";
import { READ_TIMEOUT_MS } from "./jobs";
import { openStream } from "./stream";
import type { Snapshot } from ".";
import { jobsData } from "../tests/jobsFixtures";
import starMap from "../../../schemas/views/star-map.graphql?raw";

// @ts-expect-error Vitest runs this test in Node; production source stays browser-only.
import { readFileSync } from "node:fs";

const page = readFileSync(new URL("../../index.html", import.meta.url), "utf8");

const state = (id: string, initial = false, final = false) => ({ id, name: id, initial, final, role: null, priority: 0 });
const MACHINE = { name: "board", states: [state("ready", true), state("done", false, true)], transitions: [], submachines: [], launches: {}, writers: {} };
const task = (id: string, state: string) => ({
  id, title: id, state, model: "p", impact: "low", urgency: "low", tier: "standard", source: "", assignee: null, labels: [], milestone: null as { key: string } | null, type: "task",
  dependencies: [] as { kind: "TASK" | "INCIDENT"; source: string | null; task: { key: string } | null; criterion: number | null }[], workable: true, created: 100, entered: 200, pauseReason: "", prs: [], previousLane: null, criteria: [],
  sessionActivity: null, skill: null, phase: null, substate: null, planRevisions: 0,
});
const READ = {
  tasks: { position: 7, items: [task("TASK-1", "ready")], settled: [], milestoneDone: [], archivedToday: 0, machineTasks: [] },
  board: { taskPrefix: "TASK", columns: MACHINE.states, roles: { initial: "ready", final: "done", startable: [], lanes: ["ready"] }, machines: [MACHINE], error: null },
};
const HARNESS_ROW = { machine: "harness", id: "TASK-1", title: "TASK-1", model: "p", task: "TASK-1", state: "working", steps: 1, active: 200, trail: [] };
const ROWS = { tasks: { harness: [HARNESS_ROW], ci: [] } };
const JOBS_MODEL = "/api/views/jobs/model";
const NO_JOBS = { rows: [], panes: { processing: [], idle: [] }, domainCounts: [], runHours: [], domains: [], cues: [], pools: [], error: null };
const JOBS = { view: "jobs", template: "jobs", shaper: "list", position: 3, model: NO_JOBS };
const HEALTH = { components: [{ name: "board", ready: true, detail: "" }], build: "b1", restarting: false, at: 1000 };

const PING_MS = 15_000; // the server's `_PING_S`: every subscription sends a byte at least this often
const PING = new TextEncoder().encode(": ping\n\n");

/** The GraphQL fake's task in the Summary shape the View model and the Tasks stream carry. */
const summary = ({ milestone, prs, ...t }: ReturnType<typeof task>) => ({ ...t, milestone: milestone?.key ?? null, rel: { pull_requests: prs } });

/** The Kanban's View model over the same tasks: how the server groups them is its own test's, so they all ride in `off`. */
const modelOf = ({ tasks, board }: typeof READ) => ({
  view: "kanban", template: "kanban", shaper: "group-by-state", position: tasks.position,
  model: {
    taskPrefix: board.taskPrefix, roles: board.roles, machines: board.machines, columns: [], off: tasks.items.map(summary),
    settled: tasks.settled, milestoneDone: tasks.milestoneDone, archivedToday: tasks.archivedToday, rows: tasks.machineTasks ?? [],
  },
});

/** A server's side of the page's requests: the reads answer at once, each subscription is a body the test pushes `next` frames into and that pings every PING_MS until `silent`. */
function server(read: typeof READ = READ) {
  const seen: string[] = [];
  const open: Record<string, ReadableStreamDefaultController<Uint8Array>> = {};
  const pings: Record<string, () => void> = {};
  const gone = new Set<string>();
  const control = { down: false, failRead: false, hold: false, hang: false, silent: false, stall: false, hangJobs: false, holdRows: false, failRows: false };
  const never = (init?: RequestInit) => new Promise<Response>((_, fail) => init?.signal?.addEventListener("abort", () => fail(init.signal?.reason)));
  const holds: (() => void)[] = [];
  const operations: string[] = [];
  let rest = false; // whether the open tasks stream is GET /api/tasks, whose events are bare TaskChanges
  const post = async (url: string, init?: RequestInit) => {
    if (control.down) throw new Error("unreachable");
    const body = url === "/graphql" ? (JSON.parse(String(init?.body)) as { query: string; operationName?: string }) : null;
    if (body?.operationName) operations.push(body.operationName);
    // a view's document holds its query and its subscription both: the operation it names says which one runs
    const events = url.startsWith("/api/tasks?from=");
    const jobsEvents = url.startsWith("/api/jobs?from=");
    const field = jobsEvents ? "jobs" : events ? "tasks" : body?.operationName ? (/Changes$/.test(body.operationName) ? "tasks" : undefined) : /subscription[^{]*{\s*(\w+)/.exec(body?.query ?? "")?.[1];
    const model = url === "/api/views/kanban/model";
    const rows = /Rows\d*$/.test(body?.operationName ?? "");
    // a further Star Map rows query answers one row of its own, so the page shows which parts it holds
    const part = /^StarMapRows(\d+)$/.exec(body?.operationName ?? "")?.[1];
    seen.push(rows ? "rows" : (field ?? (url === "/graphql" || model ? "read" : url)));
    if (events) rest = true;
    else if (field === "tasks") rest = false;
    if (url === JOBS_MODEL) return control.hangJobs ? never(init) : Response.json(JOBS);
    const view = /^\/api\/views\/([^/]+)/.exec(url)?.[1];
    if (view && !model) return Response.json({ name: view, query: { "star-map": starMap }[view] });
    if (rows) {
      if (control.holdRows) await new Promise<void>((go) => holds.push(go));
      const failed = control.failRows;
      control.failRows = false; // one failed read: the next connection's answers
      const data = part ? { tasks: { machineTasks: [{ ...HARNESS_ROW, id: `TASK-${part}`, task: `TASK-${part}` }] } } : ROWS;
      return failed ? new Response("{}", { status: 500 }) : Response.json({ data });
    }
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
      return new Response(new ReadableStream<Uint8Array>({
        start: (c) => {
          [open[field], pings[field], ping] = [c, quiet, setInterval(() => control.silent || c.enqueue(PING), PING_MS)];
          // as fetch errors an aborted body; one `end` already closed has nothing left to error
          init?.signal?.addEventListener("abort", () => {
            quiet();
            try { c.error(init.signal?.reason); } catch { /* closed */ }
          });
        },
        cancel: quiet,
      }));
    }
    return Response.json(model ? modelOf(read) : { data: read });
  };
  const push = (field: string, data: unknown) =>
    open[field].enqueue(new TextEncoder().encode(`event: next\ndata: ${JSON.stringify(field === "jobs" || (field === "tasks" && rest) ? data : { data: { [field]: data } })}\n\n`));
  const end = (field: string) => {
    pings[field]();
    open[field].close();
  };
  const release = () => holds.splice(0).forEach((go) => go());
  return { post, seen, operations, push, end, gone, control, release, reads: () => seen.filter((q) => q === "read").length };
}

const lanes = (sky: Snapshot) => sky.flows.find((f) => f.name === "board")!.agents.map((a) => `${a.id}:${a.state}`);

describe("openStream", () => {
  beforeEach(() => void vi.useFakeTimers());
  afterEach(() => {
    vi.restoreAllMocks();
    vi.useRealTimers();
  });

  it("reads the times in the read index.html's head started as epoch seconds, as every later read does", async () => {
    const s = server();
    const skies: Snapshot[] = [];
    const head = [...page.matchAll(/<script>([\s\S]*?)<\/script>/g)][0][1];
    const win: { location: { search: string }; __boot: object; __earlyRead?: unknown } = { location: { search: "?view=kanban" }, __boot: { query: starMap } };
    const written = modelOf(READ);
    written.model.off = [{ ...written.model.off[0], created: "1970-01-01T00:01:40.000000Z", entered: "1970-01-01T00:03:20Z" } as never];
    new Function("window", "fetch", head)(win, () => Promise.resolve(Response.json(written)));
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
    const win: { location: { search: string }; __boot: object; __earlyRead?: unknown } = { location: { search: "?view=kanban" }, __boot: { query: starMap } };
    new Function("window", "fetch", head)(win, (url: string, init: RequestInit) => {
      asked.push(url === "/graphql" ? JSON.parse(String(init.body)).operationName : url);
      return Promise.resolve(Response.json(modelOf(READ)));
    });
    vi.stubGlobal("__earlyRead", win.__earlyRead);
    const stream = openStream({ snapshot: (sky) => void skies.push(sky), live: () => {} }, s.post, undefined, "kanban");
    await vi.advanceTimersByTimeAsync(0);
    s.push("health", HEALTH);
    await vi.advanceTimersByTimeAsync(0);

    expect([asked, s.seen.filter((q) => q === "read" || q.startsWith("/api/views")), lanes(skies.at(-1)!), s.seen.includes("tasks")]).toEqual([["/api/views/kanban/model"], [], ["TASK-1:ready"], true]);
    expect((globalThis as { __earlyRead?: unknown }).__earlyRead).toBeUndefined();

    s.end("tasks");
    await vi.advanceTimersByTimeAsync(0);
    expect(s.reads()).toBe(1);
    stream.close();
    vi.unstubAllGlobals();
  });

  it.each([
    ["takes the head's read of the view it opens", "star-map", 0],
    ["asks for its own read when the head read another view", "kanban", 1],
  ])("on the Star Map, %s", async (_, headView, reads) => {
    const s = server();
    const skies: Snapshot[] = [];
    vi.stubGlobal("__earlyRead", { name: headView, query: starMap, read: Promise.resolve(Response.json({ data: READ })) });
    const stream = openStream({ snapshot: (sky) => void skies.push(sky), live: () => {} }, s.post, undefined, "star-map");
    await vi.advanceTimersByTimeAsync(0);
    s.push("health", HEALTH);
    await vi.advanceTimersByTimeAsync(0);

    expect([s.seen.filter((q) => q === "read").length, lanes(skies.at(-1)!)]).toEqual([reads, ["TASK-1:ready"]]);
    stream.close();
    vi.unstubAllGlobals();
  });

  it("takes the jobs read index.html's head started for the Star Map's first snapshot, and asks for no second", async () => {
    const s = server();
    const skies: Snapshot[] = [];
    vi.stubGlobal("__earlyRead", { name: "star-map", query: starMap, read: Promise.resolve(Response.json({ data: READ })), jobs: Promise.resolve(Response.json({ ...JOBS, items: [{ name: "nightly", started: "1970-01-01T00:01:40Z" }] })) });
    const stream = openStream({ snapshot: (sky) => void skies.push(sky), live: () => {} }, s.post, undefined, "star-map");
    await vi.advanceTimersByTimeAsync(0);
    s.push("health", HEALTH);
    await vi.advanceTimersByTimeAsync(0);

    expect([s.seen.filter((q) => q === JOBS_MODEL).length, lanes(skies.at(-1)!)]).toEqual([0, ["TASK-1:ready"]]);
    stream.close();
    vi.unstubAllGlobals();
  });

  const harness = (sky: Snapshot) => sky.flows.find((f) => f.name === "harness")?.agents.map((a) => a.id) ?? [];
  const withHarness = { ...READ, board: { ...READ.board, machines: [MACHINE, { ...MACHINE, name: "harness" }] } };

  it("draws the Star Map's tasks before its machine rows are in, then follows the changes", async () => {
    const s = server(withHarness);
    s.control.holdRows = true;
    const skies: Snapshot[] = [];
    const stream = openStream({ snapshot: (sky) => void skies.push(sky), live: () => {} }, s.post, undefined, "star-map");
    await vi.advanceTimersByTimeAsync(0);
    s.push("health", HEALTH);
    await vi.advanceTimersByTimeAsync(0);
    expect([s.operations, lanes(skies.at(-1)!), harness(skies.at(-1)!), s.seen.includes("tasks")]).toEqual([["StarMap", "StarMapRows"], ["TASK-1:ready"], [], false]);

    s.control.holdRows = false;
    s.release();
    await vi.advanceTimersByTimeAsync(0);

    expect([harness(skies.at(-1)!)[0], s.seen.includes("tasks")]).toEqual(["TASK-1", true]);
    stream.close();
  });

  it("marks the sky it hands ahead of the rows as not holding them, and the one after them as holding them", async () => {
    const s = server(withHarness);
    s.control.holdRows = true;
    const skies: Snapshot[] = [];
    const stream = openStream({ snapshot: (sky) => void skies.push(sky), live: () => {} }, s.post, undefined, "star-map");
    await vi.advanceTimersByTimeAsync(0);
    s.push("health", HEALTH);
    await vi.advanceTimersByTimeAsync(0);
    expect(skies.at(-1)!.rowsRead).toBe(false);

    s.control.holdRows = false;
    s.release();
    await vi.advanceTimersByTimeAsync(0);

    expect(skies.at(-1)!.rowsRead).toBe(true);
    stream.close();
  });

  it("reads each rows query of the Star Map's view in turn and holds them all before it follows the changes", async () => {
    const s = server(withHarness);
    const parts = [...starMap.matchAll(/^query (StarMapRows\d*)/gm)].map((m) => m[1]);
    const skies: Snapshot[] = [];
    const stream = openStream({ snapshot: (sky) => void skies.push(sky), live: () => {} }, s.post, undefined, "star-map");
    await vi.advanceTimersByTimeAsync(0);
    s.push("health", HEALTH);
    await vi.advanceTimersByTimeAsync(0);

    expect(parts.length).toBeGreaterThan(1);
    expect(s.operations).toEqual(["StarMap", ...parts, "StarMapChanges"]);
    expect(harness(skies.at(-1)!)).toEqual(parts.map((_, n) => `TASK-${n + 1}`));
    stream.close();
  });

  it("drops the connection and reads again when a Star Map rows read fails", async () => {
    const s = server(withHarness);
    s.control.failRows = true;
    const stream = openStream({ snapshot: () => {}, live: () => {} }, s.post, undefined, "star-map");
    await vi.advanceTimersByTimeAsync(RETRY_CAP_MS);

    expect([s.reads(), s.seen.filter((q) => q === "rows").length > 1, s.seen.includes("tasks")]).toEqual([2, true, true]);
    stream.close();
  });

  it("asks for the jobs while the tasks read is still unanswered, when the view draws them", async () => {
    const s = server();
    s.control.hold = true;
    const stream = openStream({ snapshot: () => {}, live: () => {} }, s.post, undefined, "star-map");
    await vi.advanceTimersByTimeAsync(0);

    expect(s.seen).toEqual(expect.arrayContaining(["read", JOBS_MODEL]));
    s.control.hold = false;
    s.release();
    stream.close();
  });

  it("reads again itself when the read index.html's head started never answers", async () => {
    const s = server();
    vi.stubGlobal("__earlyRead", { name: "kanban", read: new Promise<Response>(() => {}) });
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

  it("reads again itself when the read index.html's head started answers but never finishes its body", async () => {
    const s = server();
    vi.stubGlobal("__earlyRead", { name: "star-map", query: starMap, read: Promise.resolve({ ok: true, json: () => new Promise(() => {}) } as unknown as Response) });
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
    s.push("tasks", { id: "TASK-1", machine: "board", task: task("TASK-1", "done"), settled: null, machineTask: null });
    await vi.advanceTimersByTimeAsync(0);
    expect(lanes(skies.at(-1)!)).toEqual(["TASK-1:done"]);
    s.push("tasks", { id: "TASK-2", machine: "board", task: task("TASK-2", "ready"), settled: null, machineTask: null });
    await vi.advanceTimersByTimeAsync(24 * 3600 * 1000);
    expect(lanes(skies.at(-1)!)).toEqual(["TASK-1:done", "TASK-2:ready"]);
    expect(s.seen.length).toBe(requests);
    stream.close();
  });

  it("hands a task's model and effort to its card as two fields, each empty when the task names none", async () => {
    const skies: Snapshot[] = [];
    const s = server({ ...READ, tasks: { ...READ.tasks, items: [{ ...task("TASK-1", "ready"), model: "deep", effort: "low" }, { ...task("TASK-2", "ready"), model: null, effort: null }] as never } });
    const stream = openStream({ snapshot: (sky) => void skies.push(sky), live: () => {} }, s.post, undefined, "kanban");
    await vi.advanceTimersByTimeAsync(0);
    const agents = skies[0].flows.find((f) => f.name === "board")!.agents;
    expect(agents.map((a) => [a.model, a.effort])).toEqual([["deep", "low"], ["", ""]]);
    stream.close();
  });

  it("asks neither the Star Map's first read nor its task changes for pauseReason or readable, which no card draws", async () => {
    const queries: string[] = [];
    const s = server();
    const stream = openStream({ snapshot: () => {}, live: () => {} }, (url, init) => {
      if (url === "/graphql") queries.push(JSON.parse(String(init?.body)).query);
      return s.post(url, init);
    });
    await vi.advanceTimersByTimeAsync(0);
    const asked = queries.filter((q) => /\btasks\b/.test(q));
    expect(asked.some((q) => q.includes("tasks(from:"))).toBe(true);
    expect(asked.some((q) => /^\s*query\b/m.test(q))).toBe(true);
    for (const q of asked) expect(q.replace(/#.*$/gm, "")).not.toMatch(/\b(pauseReason|readable)\b/);
    stream.close();
  });

  const changed = (id: string, over: object = {}, position = 8) => ({ position, id, event: null, card: summary({ ...task(id, "ready"), ...over }) });

  it("reads the Kanban's View model once, then applies each TaskChange: a move, a pull request's checks, a machine's move and a leaving", async () => {
    const s = server({ ...READ, board: { ...READ.board, machines: [MACHINE, { ...MACHINE, name: "harness" }] } });
    const skies: Snapshot[] = [];
    const stream = openStream({ snapshot: (sky) => void skies.push(sky), live: () => {} }, s.post, undefined, "kanban");
    await vi.advanceTimersByTimeAsync(0);
    s.push("health", HEALTH);
    await vi.advanceTimersByTimeAsync(0);
    const requests = s.seen.length;
    const pr = { repo: "o/r", number: 5, state: "OPEN", isDraft: false, mergeable: "MERGEABLE", checks: "pending", threads: 0, mergedAt: null, mergeSha: null };
    const board = () => skies.at(-1)!.flows.find((f) => f.name === "board")!.agents[0];

    s.push("tasks", changed("TASK-1", { state: "done", pauseReason: "Task actor fault: x", milestone: { key: "m-1" }, prs: [pr] }));
    await vi.advanceTimersByTimeAsync(0);
    expect(board()).toMatchObject({ state: "done", milestone: "m-1", pause_reason: "Task actor fault: x" });
    s.push("tasks", changed("TASK-1", { state: "done", pauseReason: "Task actor fault: x", milestone: { key: "m-1" }, prs: [{ ...pr, checks: "pass" }] }));
    await vi.advanceTimersByTimeAsync(0);
    expect(skies.at(-1)!.pulls!["TASK-1"].map((p) => [p.url, p.checks])).toEqual([["https://github.com/o/r/pull/5", "pass"]]);

    s.push("tasks", { position: 9, id: "TASK-1", card: null, event: { id: "e1", machine: "harness", event: "TURN", actor: "agent", from: "idle", to: "working", at: 300 } });
    await vi.advanceTimersByTimeAsync(0);
    expect(skies.at(-1)!.flows.find((f) => f.name === "harness")!.agents).toMatchObject([{ id: "TASK-1", state: "working", active: 300, steps: 1, trail: [{ state: "working", event: "TURN", at: 300, id: "e1" }] }]);
    s.push("tasks", { position: 10, id: "TASK-1", card: null, event: null });
    await vi.advanceTimersByTimeAsync(0);

    expect([lanes(skies.at(-1)!), skies.at(-1)!.milestone_done, skies.at(-1)!.archived_today, skies.at(-1)!.settled["TASK-1"]?.state]).toEqual([[], { "m-1": 1 }, 0, "done"]);
    expect([s.seen.length, s.operations]).toEqual([requests, []]);
    stream.close();
  });

  it("counts a Task that left the list from an open State as archived, and takes back a settled one that reopens", async () => {
    const settled = { id: "TASK-2", state: "done", at: 300, created: 100, title: "TASK-2", model: null, effort: null, milestone: "m-1", labels: [] };
    const s = server({ ...READ, tasks: { ...READ.tasks, settled: [settled] as never, milestoneDone: [{ milestone: "m-1", done: 1 }] as never } });
    const skies: Snapshot[] = [];
    const stream = openStream({ snapshot: (sky) => void skies.push(sky), live: () => {} }, s.post, undefined, "kanban");
    await vi.advanceTimersByTimeAsync(0);
    s.push("health", HEALTH);
    await vi.advanceTimersByTimeAsync(0);

    s.push("tasks", { position: 8, id: "TASK-1", card: null, event: null });
    s.push("tasks", changed("TASK-2", {}, 9));
    await vi.advanceTimersByTimeAsync(0);

    expect([lanes(skies.at(-1)!), skies.at(-1)!.archived_today, skies.at(-1)!.milestone_done, skies.at(-1)!.settled]).toEqual([["TASK-2:ready"], 1, { "m-1": 0 }, {}]);
    stream.close();
  });

  it("asks its first read and its task changes for who froze each task, which the card draws as frozen", async () => {
    const queries: string[] = [];
    const s = server();
    const skies: Snapshot[] = [];
    const stream = openStream({ snapshot: (sky) => void skies.push(sky), live: () => {} }, (url, init) => {
      if (url === "/graphql") queries.push(JSON.parse(String(init?.body)).query);
      return s.post(url, init);
    });
    await vi.advanceTimersByTimeAsync(0);
    const asked = queries.filter((q) => q.startsWith("query { tasks") || q.includes("tasks(from:"));
    expect(asked).toHaveLength(6); // the first read, its four rows reads and its changes post the one document
    for (const q of asked) expect(q).toContain("frozen { by at reason }");

    const frozen = { by: "operator", at: "2026-11-29 03:16", reason: "hold for the round" };
    s.push("health", HEALTH);
    s.push("tasks", { id: "TASK-1", machine: "board", task: { ...task("TASK-1", "ready"), frozen }, settled: null, machineTask: null });
    await vi.advanceTimersByTimeAsync(0);
    expect(skies.at(-1)!.flows.find((f) => f.name === "board")!.agents.find((a) => a.id === "TASK-1")!.frozen).toEqual(frozen);
    stream.close();
  });

  it("asks for a task's dependencies by key and not the fields the first draw never reads, and holds a milestone it is sent and the dependencies on its card as keys, `#N` naming a criterion waited on", async () => {
    const queries: string[] = [];
    const linked = { ...task("TASK-1", "ready"), milestone: { key: "m-1" }, dependencies: [
      { kind: "TASK" as const, source: null, task: { key: "TASK-5" }, criterion: null }, { kind: "TASK" as const, source: null, task: { key: "TASK-6" }, criterion: 2 },
      { kind: "INCIDENT" as const, source: "incident.ci.wedged", task: { key: "TASK-7" }, criterion: null },
    ] };
    const s = server({ ...READ, tasks: { ...READ.tasks, items: [linked] } });
    const skies: Snapshot[] = [];
    const stream = openStream({ snapshot: (sky) => void skies.push(sky), live: () => {} }, (url, init) => {
      if (url === "/graphql") queries.push(JSON.parse(String(init?.body)).query);
      return s.post(url, init);
    });
    await vi.advanceTimersByTimeAsync(0);
    s.push("health", HEALTH);
    await vi.advanceTimersByTimeAsync(0);
    for (const q of queries.filter((q) => q.startsWith("query { tasks") || q.includes("tasks(from:")))
      expect(q).toContain("dependencies { kind source task { key } criterion }");
    // the card's fragment alone: the rest of the posted view document reads milestones and skills of its own
    const selected = /^fragment StarMapCard[\s\S]*?\n\}/m.exec(queries.find((q) => q.includes("fragment StarMapCard"))!)![0];
    for (const unused of ["description", "milestone", "skill", "awaiting", "slotHeld", "previousLane"]) expect(selected).not.toContain(unused);
    const agent = skies.at(-1)!.flows.find((f) => f.name === "board")!.agents.find((a) => a.id === "TASK-1")!;
    expect([agent.milestone, agent.dependencies]).toEqual(["m-1", ["TASK-5", "TASK-6#2", "TASK-7"]]);
    expect(agent.incident_parks).toEqual([{ id: "TASK-7", source: "incident.ci.wedged" }]);
    stream.close();
  });

  const settle = () => vi.advanceTimersByTimeAsync(0);

  it("reads the Kanban's View model off the Star Map and the Star Map's stored view on it, and reconnects with the other's on a switch", async () => {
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
    expect(s.seen.filter((url) => url.startsWith("/api/views/"))).toEqual([JOBS_MODEL, "/api/views/star-map"]);
    expect(s.operations).toEqual(["StarMap", "StarMapRows", "StarMapRows2", "StarMapRows3", "StarMapRows4", "StarMapChanges"]);
    stream.close();
  });
  const open = async (read = READ, handlers: Partial<Parameters<typeof openStream>[0]> = {}, view: Parameters<typeof openStream>[3] = "star-map") => {
    const s = server(read);
    const skies: Snapshot[] = [];
    const stream = openStream({ snapshot: (sky) => void skies.push(sky), live: () => {}, ...handlers }, s.post, undefined, view);
    await settle();
    return { s, skies, stream, last: () => skies.at(-1)! };
  };
  const health = (over: Partial<typeof HEALTH> = {}, ready = true) => ({ ...HEALTH, components: [{ name: "board", ready, detail: "" }], ...over });

  describe("what each view needs", () => {
    const followed = (s: ReturnType<typeof server>) => [JOBS_MODEL, "jobs"].map((q) => s.seen.includes(q));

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

      expect([s.seen.filter((q) => q === JOBS_MODEL).length, s.seen.includes("jobs"), last().jobsRead]).toEqual([1, true, true]);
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

    it("is live from the first health event, and any of its streams ending drops the connection, which reads the board again at once", async () => {
      for (const field of ["health", "tasks", "jobs"]) {
        const links: string[] = [];
        const { s, stream } = await open(READ, { link: (l) => void links.push(l) });
        s.push("health", health());
        await settle();
        expect(links).toEqual(["live"]);

        s.end(field);
        await vi.advanceTimersByTimeAsync(GRACE_MS);

        expect([field, s.reads(), links]).toEqual([field, 2, ["live", "retrying"]]);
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
      const stream = openStream({ snapshot: (sky) => void skies.push(sky), live: () => {} }, s.post, undefined, "star-map");
      await settle();
      s.push("health", HEALTH);
      await settle();
      expect([s.reads(), skies.length]).toEqual([1, 0]);

      s.control.hangJobs = false;
      timeouts[1]?.abort(new DOMException("timed out", "TimeoutError"));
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
      const stream = openStream({ snapshot: () => {}, live: () => {}, link: (l) => void links.push(l) }, s.post, undefined, "star-map");
      await settle();
      s.push("health", HEALTH);
      await settle();
      timeouts[1]?.abort(new DOMException("timed out", "TimeoutError"));
      await vi.advanceTimersByTimeAsync(RETRY_CAP_MS);
      timeouts[2]?.abort(new DOMException("timed out", "TimeoutError"));
      await vi.advanceTimersByTimeAsync(GRACE_MS);

      expect([s.reads(), links.at(-1)]).toEqual([2, "retrying"]);
      stream.close();
    });
  });

  describe("its health", () => {
    it("hands the first Board over flagged reading, and again without the flag once the server's board is ready", async () => {
      const { s, skies, stream } = await open();
      expect(skies.map((k) => k.reading)).toEqual([true]);

      s.push("health", health());
      await settle();

      expect(skies.map((k) => k.reading)).toEqual([true, false]);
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
    const gone = (id: string) => ({ id, machine: "board", task: null, settled: null, machineTask: null });
    const settledAs = (id: string, state: string, milestone: string) => ({ id, machine: "board", task: null, machineTask: null, settled: { id, state, at: 300, created: 100, title: id, model: null, milestone, labels: [] } });
    const shown = async () => {
      const it = await open();
      it.s.push("health", health());
      await settle();
      return it;
    };

    it("counts a task the board no longer holds and no settled entry shows as archived, once, and a task that settles in the final lane as completed in its milestone", async () => {
      const { s, last, stream } = await shown();

      s.push("tasks", gone("TASK-1"));
      s.push("tasks", gone("TASK-1"));
      await settle();
      expect([lanes(last()), last().archived_today, last().milestone_done]).toEqual([[], 1, {}]);

      s.push("tasks", { id: "TASK-2", machine: "board", task: task("TASK-2", "ready"), settled: null, machineTask: null });
      s.push("tasks", settledAs("TASK-2", "done", "m1"));
      await settle();

      expect([lanes(last()), last().archived_today, last().milestone_done, last().settled["TASK-2"]?.state]).toEqual([[], 1, { m1: 1 }, "done"]);
      s.push("tasks", { id: "TASK-2", machine: "board", task: task("TASK-2", "ready"), settled: null, machineTask: null });
      await settle();
      expect([lanes(last()), last().milestone_done, last().settled]).toEqual([["TASK-2:ready"], { m1: 0 }, {}]);
      stream.close();
    });

    it("reads a task's pull requests off the task, and drops them with it", async () => {
      const { s, last, stream } = await shown();
      const pr = { repo: "o/r", number: 5, state: "OPEN", isDraft: false, mergeable: "MERGEABLE", checks: "pass", threads: 0, mergedAt: null, mergeSha: null };

      s.push("tasks", { id: "TASK-1", machine: "board", task: { ...task("TASK-1", "ready"), prs: [pr] }, settled: null, machineTask: null });
      await settle();
      expect(last().pulls?.["TASK-1"]?.map((p) => [p.url, p.merged])).toEqual([["https://github.com/o/r/pull/5", false]]);

      s.push("tasks", gone("TASK-1"));
      await settle();
      expect(last().pulls).toEqual({});
      stream.close();
    });

    it("hands over a pull request whose checks change while its task's card stays as it was", async () => {
      const { s, last, skies, stream } = await shown();
      const pr = { repo: "o/r", number: 5, state: "OPEN", isDraft: false, mergeable: "MERGEABLE", checks: "pending", threads: 0, mergedAt: null, mergeSha: null };
      const change = (checks: string) => ({ id: "TASK-1", machine: "board", task: { ...task("TASK-1", "ready"), prs: [{ ...pr, checks }] }, settled: null, machineTask: null });
      s.push("tasks", change("pending"));
      await settle();
      const before = skies.length;

      s.push("tasks", change("pass"));
      await settle();

      expect([skies.length, last().pulls?.["TASK-1"]?.[0].checks]).toEqual([before + 1, "pass"]);
      stream.close();
    });

    it("carries the jobs, their domains and the scheduler's error as the jobs change, and puts no run on a card", async () => {
      const { s, last, stream } = await shown();
      const run = { runId: "r1", task: "TASK-1", startedAt: "2026-11-25T01:00:00Z", status: "running", url: "http://t/r1", step: "a", stepStartedAt: "", steps: {} };
      const deliver = { name: "deliver", status: "running", runId: "", startedAt: "", finishedAt: "", schedule: [], stats: null, rerun: null, startUrl: "", steps: [], active: [run], failed: [], closed: [] };
      const { model } = jobsData({ now: 1, dags: [deliver as never], domains: [{ name: "Ops", dags: [{ name: "deliver" }] }] });

      s.push("jobs", { ...model, error: "temporal down" });
      await settle();

      expect(last().flows[0].agents[0].runs).toBeUndefined();
      expect([last().dags?.map((d) => d.name), last().domains?.map((d) => d.name), last().error]).toEqual([["deliver"], ["Ops"], "temporal down"]);
      stream.close();
    });

    it("starts a job run and shows its row change from the jobs stream alone, with no request after the first View model read", async () => {
      const { s, last, stream } = await shown();
      const deliver = (status: string, active: object[]) => ({ name: "deliver", status, runId: "", startedAt: "", finishedAt: "", schedule: [], stats: null, rerun: null, startUrl: "", steps: [], active, failed: [], closed: [] });
      const model = (status: string, active: object[]) => jobsData({ now: 1, dags: [deliver(status, active) as never], domains: [{ name: "Ops", dags: [{ name: "deliver" }] }] }).model;
      s.push("jobs", model("succeeded", []));
      await settle();
      const requests = s.seen.length;
      expect(last().jobs?.rows.map((r) => [r.name, r.phase])).toEqual([["deliver", "ok"]]);

      s.push("jobs", model("running", [{ runId: "r1", status: "running", startedAt: "2026-11-25T01:00:00Z", step: "a", stepStartedAt: "", steps: {} }]));
      await vi.advanceTimersByTimeAsync(24 * 3600 * 1000);

      expect(last().jobs?.rows.map((r) => [r.name, r.phase])).toEqual([["deliver", "running"]]);
      expect(s.seen.length).toBe(requests);
      stream.close();
    });

    it("reads the jobs View model again when the server no longer holds the position the jobs stream asked from", async () => {
      const { s, stream } = await shown();
      s.gone.add("jobs");
      s.end("jobs");
      await vi.advanceTimersByTimeAsync(GRACE_MS);

      expect(s.seen.filter((q) => q === JOBS_MODEL).length).toBeGreaterThan(1);
      stream.close();
    });

    it("places a machine's task on that machine, replacing the place it held, and leaves the Board alone", async () => {
      const lifecycle = { ...MACHINE, name: "build", states: [state("fetch", true), state("done", false, true)] };
      const { s, last, stream } = await open({ ...READ, board: { ...READ.board, machines: [MACHINE, lifecycle] } });
      s.push("health", health());
      await settle();
      const run = (at: string) => ({ id: "s1", machine: "build", task: null, settled: null, machineTask: { id: "s1", title: "s", model: "", task: "TASK-1", state: at, steps: [], active: 5, trail: [] } });
      const agents = () => last().flows.find((f) => f.name === "build")!.agents.map((a) => `${a.id}:${a.state}`);

      s.push("tasks", run("fetch"));
      await settle();
      expect([agents(), lanes(last())]).toEqual([["s1:fetch"], ["TASK-1:ready"]]);

      s.push("tasks", run("done"));
      await settle();
      expect(agents()).toEqual(["s1:done"]);
      stream.close();
    });
  });
});
