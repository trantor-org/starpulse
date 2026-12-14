import { describe, expect, it, vi } from "vitest";
import { MoveStore, place, type Post, type Reply } from "./move";
import { boardCount, assigneeOptions, chainOf, chainRole, columnsOf, holdCounts, holders, labelSuggestions, layout, milestoneOptions, milestoneOutline, stackOf, whyHidden } from "../../host/derive";
import { NO_PREFS, applySuggestion, applyTaskRecord, filtersActive, hideMilestone, hideTask, kanbanTasks, show, showAll, toggleFold, withRecordPulls, type KanbanTask } from "./kanbanModel";
import { byId, climb, offBoardTask, prReadState, storedPhase } from "./kanbanModel";
import type { Sky } from "../../render/sky";
import phaseCases from "../../../../../tests/fixtures/board/phase_cases.json";
import { merge } from "../../render/sky";
import { LIFECYCLE_COLUMNS, LIFECYCLE_ROLES } from "../../tests/lifecycleRoles";
import type { TaskRecord } from "./taskViewModel";
import { sessionNickname } from "./nickname";
import type { Pull, RawTask, Snapshot } from "../../api";

const NAMES = { ready: "Ready", waiting: "Waiting", in_progress: "In progress", review: "Review", verifying: "Verifying", needs_attention: "Needs attention", done: "Done" };
const task = (id: string, lane: string, milestone = "", at = 0, entered = 0): KanbanTask => ({
  id, title: id, lane, milestone, labels: [], assignee: "", dependencies: [], openDeps: 0, prs: [], pauseReason: "", live: at ? { machine: "m", state: "s", at } : null, released: false, moves: {}, entered, created: null, workableSince: null, machines: [],
});
const view = (tasks: KanbanTask[], prefs = NO_PREFS) => layout(tasks, NAMES, LIFECYCLE_ROLES, prefs);
const column = (v: ReturnType<typeof view>, id: string) => v.columns.find((c) => c.id === id)!;
const headers = (v: ReturnType<typeof view>, id: string) => column(v, id).buckets.map((b) => b.milestone);

describe("a pending move", () => {
  it("sorts the card first in its new column, ahead of cards already there", () => {
    const store = new MoveStore(vi.fn<Post>(() => new Promise<Reply>(() => {})), () => 900);
    const moving = task("PROJ-1", "ready", "", 0, 10);
    void store.drop({ ...moving, moves: { in_progress: { allowed: true, reason: "", skill: "" } } }, "in_progress");

    const v = view(place([task("PROJ-2", "in_progress", "", 0, 500), moving], store.get()));

    expect(column(v, "in_progress").buckets[0].tasks.map((t) => t.id)).toEqual(["PROJ-1", "PROJ-2"]);
  });
});

describe("the columns", () => {
  it("are the seven Board states in order, named by the machine, and draw no other lane", () => {
    const v = view([task("PROJ-1", "new"), task("PROJ-2", "ready")]);

    expect(v.columns.map((c) => c.name)).toEqual(["Ready", "Waiting", "In progress", "Review", "Verifying", "Needs attention"]);
    expect(v.columns.map((c) => c.count)).toEqual([1, 0, 0, 0, 0, 0]);
  });

  it("draw a task resting in Verifying, which a merged task with post-merge QA items waits in", () => {
    const v = view([task("PROJ-1", "verifying")]);

    expect(column(v, "verifying").count).toBe(1);
    expect(v.shown).toBe(1);
  });

  it("draw the verifying State the machine names between Review and Needs attention, so Review holds only review tasks", () => {
    const names = { ...NAMES, verifying: "Verifying" };
    const roles = { ...LIFECYCLE_ROLES, verifying: "verifying", lanes: ["ready", "waiting", "in_progress", "review", "verifying", "needs_attention"] };
    const v = layout([task("PROJ-1", "review"), task("PROJ-2", "verifying"), task("PROJ-3", "verifying")], names, roles, NO_PREFS);

    expect(v.columns.map((c) => c.name)).toEqual(["Ready", "Waiting", "In progress", "Review", "Verifying", "Needs attention"]);
    expect(column(v, "review").buckets.flatMap((b) => b.tasks.map((t) => t.id))).toEqual(["PROJ-1"]);
    expect(column(v, "verifying").count).toBe(2);
    expect(column(v, "verifying").role).toBe("verifying");
  });

  it("are the lanes a native board's snapshot lists, so its first-lane task is drawn and its Done is not", () => {
    const native = { to_do: "To Do", in_progress: "In Progress", done: "Done" };
    const roles = { lanes: ["to_do", "in_progress"] };
    const v = layout([task("TASK-1", "to_do"), task("TASK-2", "done")], native, roles, NO_PREFS);

    expect(columnsOf(roles)).toEqual(["to_do", "in_progress"]);
    expect(v.columns.map((c) => [c.id, c.name, c.count])).toEqual([["to_do", "To Do", 1], ["in_progress", "In Progress", 0]]);
    expect(v.shown).toBe(1);
    expect(assigneeOptions([task("TASK-1", "to_do")], columnsOf(roles))).toEqual([{ value: "", count: 1 }]);
  });

  it("are the lanes the snapshot lists in its order, so a State only the machine names, such as Verifying, is drawn", () => {
    const lanes = ["ready", "waiting", "in_progress", "review", "verifying", "needs_attention"];
    const names = Object.fromEntries(lanes.map((id) => [id, id]));

    expect(columnsOf({ ...LIFECYCLE_ROLES, lanes })).toEqual(lanes);
    expect(layout([task("TASK-1", "verifying")], names, { ...LIFECYCLE_ROLES, lanes }, NO_PREFS).columns.map((c) => [c.id, c.count])).toContainEqual(["verifying", 1]);
  });

  it("are the snapshot's lanes unchanged, even when no ready State is named and a lane is New or Done", () => {
    const lanes = ["new", "ready", "done", "completed"];
    const { ready: _ready, ...roles } = { ...LIFECYCLE_ROLES, lanes };

    expect(columnsOf(roles)).toBe(lanes);
    expect(columnsOf({ ...LIFECYCLE_ROLES, lanes })).toBe(lanes);
  });

  it("draw no column before the snapshot lists lanes, with no client-side guess", () => {
    const { lanes: _lanes, ...roles } = LIFECYCLE_ROLES;

    expect(columnsOf(roles)).toEqual([]);
    expect(layout([task("TASK-1", "ready")], NAMES, roles, NO_PREFS).shown).toBe(0);
  });

  it("order a column's cards by when each entered the column, newest first, then by id, newest first", () => {
    const v = view([task("PROJ-1", "ready", "", 0, 10), task("PROJ-2", "ready", "", 0, 30), task("PROJ-9", "ready", "", 0, 20), task("PROJ-10", "ready", "", 0, 20)]);

    expect(column(v, "ready").buckets[0].tasks.map((t) => t.id)).toEqual(["PROJ-2", "PROJ-10", "PROJ-9", "PROJ-1"]);
  });

  it("hold a card's place when only its session activity advances", () => {
    const ids = (at: number) => column(view([task("PROJ-1", "in_progress", "", at, 10), task("PROJ-2", "in_progress", "", 5, 20)]), "in_progress").buckets[0].tasks.map((t) => t.id);

    expect(ids(1)).toEqual(["PROJ-2", "PROJ-1"]);
    expect(ids(99)).toEqual(ids(1));
  });
});

describe("milestone buckets", () => {
  const tasks = [
    task("PROJ-1", "ready", "m-9"), task("PROJ-2", "ready", ""), task("PROJ-3", "ready", "m-12"),
    task("PROJ-4", "review", "m-10"), task("PROJ-5", "review", "m-12"), task("PROJ-6", "review", ""),
  ];

  it("run newest milestone first by number, not text, with No milestone last, in every column", () => {
    const v = view(tasks);

    expect(headers(v, "ready")).toEqual(["m-12", "m-9", ""]);
    expect(headers(v, "review")).toEqual(["m-12", "m-10", ""]);
    expect(column(v, "ready").buckets.map((b) => b.tasks.length)).toEqual([1, 1, 1]);
  });

  it("fold in every column when one header folds, and open again on the second click", () => {
    const folded = view(tasks, toggleFold(NO_PREFS, "m-12"));

    expect(["ready", "review"].map((id) => column(folded, id).buckets.find((b) => b.milestone === "m-12")!.folded)).toEqual([true, true]);
    expect(["ready", "review"].map((id) => column(folded, id).buckets.find((b) => b.milestone === "")!.folded)).toEqual([false, false]);
    expect(column(folded, "ready").count).toBe(3);

    const open = view(tasks, toggleFold(toggleFold(NO_PREFS, "m-12"), "m-12"));
    expect(open.columns.flatMap((c) => c.buckets).some((b) => b.folded)).toBe(false);
  });
});

describe("hiding", () => {
  const tasks = [
    task("PROJ-1", "ready", "m-12"), task("PROJ-2", "ready", "m-12"), task("PROJ-3", "ready", "m-9"),
    task("PROJ-4", "in_progress", "m-12"), task("PROJ-5", "done", "m-9"),
  ];

  it("takes a hidden milestone out of every column and the counts", () => {
    const v = view(tasks, hideMilestone(NO_PREFS, "m-12"));

    expect(headers(v, "ready")).toEqual(["m-9"]);
    expect(column(v, "in_progress").buckets).toEqual([]);
    expect(v.columns.map((c) => c.count)).toEqual([1, 0, 0, 0, 0, 0]);
    expect([v.shown, v.total]).toEqual([1, 4]);
  });

  it("takes a hidden task out of its column and the counts, and leaves its milestone's other cards", () => {
    const v = view(tasks, hideTask(NO_PREFS, "PROJ-1"));

    expect(column(v, "ready").buckets.find((b) => b.milestone === "m-12")!.tasks.map((t) => t.id)).toEqual(["PROJ-2"]);
    expect(column(v, "ready").count).toBe(2);
    expect(v.shown).toBe(3);
  });

  it("shows one item back, or everything at once", () => {
    const hidden = hideTask(hideMilestone(NO_PREFS, "m-12"), "PROJ-3");

    expect(view(tasks, hidden).shown).toBe(0);
    expect(view(tasks, show(hidden, "milestone", "m-12")).shown).toBe(3);
    expect(view(tasks, show(hidden, "task", "PROJ-3")).shown).toBe(1);
    expect(view(tasks, showAll(hidden)).shown).toBe(4);
    expect(showAll(hidden)).toEqual(NO_PREFS);
  });

  it("lists what is hidden, so the Hidden chip can name it and shows only while something is", () => {
    expect(view(tasks).hidden).toBe(0);
    expect(view(tasks, hideTask(hideMilestone(NO_PREFS, "m-12"), "PROJ-3")).hidden).toBe(2);
  });

  it("never mutates the prefs it was given", () => {
    const before = hideMilestone(NO_PREFS, "m-12");
    hideTask(before, "PROJ-1");
    toggleFold(before, "m-9");

    expect([...before.hiddenTasks, ...before.folded]).toEqual([]);
    expect([...NO_PREFS.hiddenMilestones]).toEqual([]);
  });
});

describe("the cards drawn from a snapshot", () => {
  const pull = (number: number, checks: Pull["checks"], threads = 0): Pull => ({ number, repo: "o/r", url: `https://github.com/o/r/pull/${number}`, checks, merged: false, merge_sha: null, merged_at: null, threads, stale: false });
  const agent = (id: string, state: string, extra: Partial<RawTask> = {}): RawTask => ({ id, title: `title ${id}`, state, model: "", ...extra });
  const machine = { states: [], transitions: [] } as never;
  const snapshot = (): Snapshot => ({
    graphs: ["board", "temporal", "in-progress"],
    dags: [],
    flows: [
      { name: "board", machine, agents: [
        agent("PROJ-1", "in_progress", { model: "deep", effort: "low", assignee: "@alice", milestone: "m-12", labels: ["size-8"], dependencies: ["PROJ-2", "PROJ-3", "PROJ-4"], prs: ["https://github.com/o/r/pull/7"] }),
        agent("PROJ-2", "review"), agent("PROJ-3", "done"),
      ] },
      { name: "in-progress", machine, agents: [agent("PROJ-1", "pr_opened", { task: "PROJ-1", active: 500 })] },
    ],
    pulls: { "PROJ-1": [pull(7, "pass", 2)] },
    roles: LIFECYCLE_ROLES,
    settled: { "PROJ-4": { state: "completed", at: null, created: null, title: "t", model: "" } },
    error: null,
    now: 600,
  });

  it("names on the card only the incident owners still open, and keeps every park", () => {
    const snap = snapshot();
    snap.flows[0].agents[0].incident_parks = [{ id: "PROJ-2", source: "s" }, { id: "PROJ-3", source: "s" }];
    const t = kanbanTasks(merge(snap)).find((x) => x.id === "PROJ-1")!;
    expect(t.openParks).toEqual([{ id: "PROJ-2", source: "s" }]);
    expect(t.parks).toHaveLength(2);
  });

  it("carry the moves a delta put on the agent itself, and none otherwise", () => {
    const guarded = { in_progress: { allowed: false, reason: "needs a plan" } } as never;
    const snap = snapshot();
    snap.flows[0].agents[1] = { ...snap.flows[0].agents[1], moves: guarded };

    const cards = Object.fromEntries(kanbanTasks(merge(snap)).map((t) => [t.id, t.moves]));

    expect(cards).toMatchObject({ "PROJ-2": guarded, "PROJ-3": {} });
  });

  it("carry the reason a paused task waits for a person, empty when it has none", () => {
    const snap = snapshot();
    snap.flows[0].agents[0] = { ...snap.flows[0].agents[0], pause_reason: "Task actor fault: x" };

    const [paused, other] = kanbanTasks(merge(snap));

    expect([paused.pauseReason, other.pauseReason]).toEqual(["Task actor fault: x", ""]);
  });

  it("carry the numbered criteria and Definition of Done a snapshot entry keeps, and none it slimmed off", () => {
    const snap = snapshot();
    const [first] = snap.flows[0].agents;
    snap.flows[0].agents[0] = { ...first, criteria: [{ text: "Ships", checked: true }], definition_of_done: [{ text: "Docs", checked: false }] };

    const [kept, slimmed] = kanbanTasks(merge(snap));

    expect(kept).toMatchObject({ acceptanceCriteria: [{ n: 1, text: "Ships", checked: true }], definitionOfDone: [{ n: 1, text: "Docs", checked: false }] });
    expect(slimmed.acceptanceCriteria).toBeUndefined();
    expect(slimmed.definitionOfDone).toBeUndefined();
  });

  it("carry the task's closed stays in the working lane", () => {
    const snap = snapshot();
    snap.flows[0].agents[0] = { ...snap.flows[0].agents[0], worked: { seconds: 10800, stays: 2 } };

    expect(kanbanTasks(merge(snap)).find((t) => t.id === "PROJ-1")?.worked).toEqual({ seconds: 10800, stays: 2 });
  });

  it("carry the milestone, model, effort, labels, pull requests and the machine that last placed the task", () => {
    const [t] = kanbanTasks(merge(snapshot())).filter((x) => x.id === "PROJ-1");

    expect(t).toMatchObject({
      lane: "in_progress", milestone: "m-12", model: "deep", effort: "low", assignee: "@alice", labels: ["size-8"], prs: [pull(7, "pass", 2)],
      live: { machine: "in-progress", state: "pr_opened", at: 500 },
    });
  });

  it("carry the source of a mapped machine on the live line, and none for a local machine", () => {
    const snap = snapshot();
    snap.flows.push({ name: "ci", machine: { states: [], transitions: [], source: "GitHub" } as never, agents: [agent("PROJ-1", "queued", { task: "PROJ-1", active: 550 })] });
    const live = (s: Snapshot) => kanbanTasks(merge(s)).find((t) => t.id === "PROJ-1")!.live;

    expect(live(snap)).toMatchObject({ machine: "ci", state: "queued", source: "GitHub" });
    expect(live(snapshot())!.source).toBeUndefined();
  });

  it("draw a ci state from the check status of the task's open pull requests, so the dot and the card agree", () => {
    const live = (state: string, checks: "pass" | "pending" | "failing" | "none") => {
      const snap = snapshot();
      snap.flows.push({ name: "ci", machine: { states: [], transitions: [] } as never, agents: [agent("PROJ-1", state, { task: "PROJ-1", active: 550 })] });
      snap.pulls = { "PROJ-1": [pull(7, checks, 2)] };
      return kanbanTasks(merge(snap)).find((t) => t.id === "PROJ-1")!.live!.state;
    };

    expect(live("failing", "pass")).toBe("passing");
    expect(live("passing", "failing")).toBe("failing");
    expect(live("passing", "pending")).toBe("running");
    expect(live("running", "pass")).toBe("passing");
    expect(live("queued", "failing")).toBe("queued");
    expect(live("failing", "none")).toBe("failing");
  });

  it("name the skill the machine's submachine link declares on the live line, and none when the link names none", () => {
    const link = { state: "in_progress", machine: "in-progress", exits: {}, parent: "board", when: "" };
    const snap = snapshot();
    snap.flows[0].machine = { states: [], transitions: [], submachines: [{ ...link, skill: "review-fix" }] } as never;
    const live = (s: Snapshot) => kanbanTasks(merge(s)).find((t) => t.id === "PROJ-1")!.live;

    expect(live(snap)).toMatchObject({ machine: "in-progress", skill: "review-fix" });
    snap.flows[0].machine = { states: [], transitions: [], submachines: [{ ...link, skill: "" }] } as never;
    expect(live(snap)!.skill).toBeUndefined();
    expect(live(snapshot())!.skill).toBeUndefined();
  });

  it("carry the verdict on each column the task may move to, and none for a task the snapshot gives none", () => {
    const moves = { review: { allowed: false, reason: "no render approval", skill: "designing-ui" }, ready: { allowed: true, reason: "", skill: "" } };
    const snap = snapshot();
    snap.flows[0].agents[0].moves = moves;
    const tasks = kanbanTasks(merge(snap));

    expect(tasks.find((t) => t.id === "PROJ-1")!.moves).toEqual(moves);
    expect(tasks.find((t) => t.id === "PROJ-2")!.moves).toEqual({});
  });

  it("count a dependency open only while it is on the Board and not Done", () => {
    const tasks = kanbanTasks(merge(snapshot()));

    expect(tasks.find((t) => t.id === "PROJ-1")!.openDeps).toBe(1);
    expect(tasks.find((t) => t.id === "PROJ-2")!.openDeps).toBe(0);
  });

  it("mark a Ready task whose last Board move was out of Waiting as released, whatever machine last placed it", () => {
    const snap = snapshot();
    snap.flows[0].agents.push(
      agent("PROJ-5", "ready", { previous: "waiting" }), agent("PROJ-6", "ready", { previous: "review" }),
      agent("PROJ-7", "ready"), agent("PROJ-8", "in_progress", { previous: "waiting" }),
    );
    snap.flows[1].agents.push(agent("PROJ-5", "pr_opened", { task: "PROJ-5", active: 400 }));
    const released = Object.fromEntries(kanbanTasks(merge(snap)).map((t) => [t.id, t.released]));

    expect(released).toMatchObject({ "PROJ-5": true, "PROJ-6": false, "PROJ-7": false, "PROJ-8": false });
    expect(kanbanTasks(merge(snap)).find((t) => t.id === "PROJ-5")!.live).toMatchObject({ machine: "in-progress", state: "pr_opened" });
  });

  it("carry when the task entered its column, and 0 when the snapshot gives no time", () => {
    const snap = snapshot();
    snap.flows[0].agents[0].entered = 450;
    const tasks = kanbanTasks(merge(snap));

    expect([tasks.find((t) => t.id === "PROJ-1")!.entered, tasks.find((t) => t.id === "PROJ-2")!.entered]).toEqual([450, 0]);
  });

  it("list the pull requests a task cites before GitHub has been read for them, as unread", () => {
    const snap = snapshot();
    snap.pulls = {};
    const [t] = kanbanTasks(merge(snap)).filter((x) => x.id === "PROJ-1");

    expect(t.prs).toEqual([{ ...pull(7, "none"), stale: true }]);
  });

  it("carry when the task was created, and null when the board does not say", () => {
    const snap = snapshot();
    snap.flows[0].agents[0].created = 120;
    const tasks = kanbanTasks(merge(snap));

    expect([tasks.find((t) => t.id === "PROJ-1")!.created, tasks.find((t) => t.id === "PROJ-2")!.created]).toEqual([120, null]);
  });

  it("carry every machine the task is in with its state, source, model, steps, when it last moved and its trail, and none for a task in no machine", () => {
    const snap = snapshot();
    snap.flows[0].agents[0].model = "@alice";
    const trail = [{ state: "branch_pushed", event: "push", at: 400 }, { state: "pr_opened", event: "pr", at: 500 }];
    snap.flows[1].agents[0].trail = trail;
    snap.flows[1].agents[0].steps = 4;
    snap.flows.push({ name: "ci", machine: { states: [], transitions: [], source: "GitHub" } as never, agents: [agent("PROJ-1", "running", { task: "PROJ-1", active: 550 })] });
    const tasks = kanbanTasks(merge(snap));

    expect(tasks.find((t) => t.id === "PROJ-1")!.machines).toEqual([
      { machine: "in-progress", state: "pr_opened", at: 500, model: "@alice", steps: 4, trail },
      { machine: "ci", state: "running", at: 550, source: "GitHub", model: "@alice", steps: 0, trail: [] },
    ]);
    expect(tasks.find((t) => t.id === "PROJ-2")!.machines).toEqual([]);
  });

  it("read each machine's sessions once however many tasks the Board holds, so a large board's cards build in one pass", () => {
    const sky = merge(snapshot());
    let reads = 0;
    for (const f of Object.values(sky.flows).filter((f) => f.name !== "board")) {
      const agents = f.agents;
      Object.defineProperty(f, "agents", { get: () => (reads++, agents) });
    }
    const machines = Object.values(sky.flows).length - 1;
    kanbanTasks(sky);

    expect(sky.board.agents.length).toBeGreaterThan(1);
    expect(reads).toBe(machines);
  });

  it("have no milestone, pull requests or machine when the snapshot names none", () => {
    expect(kanbanTasks(merge(snapshot())).find((t) => t.id === "PROJ-2")).toMatchObject({ milestone: "", prs: [], live: null });
  });

  it("refreshes every card field the full record carries immediately after a successful save", () => {
    const before = kanbanTasks(merge(snapshot())).find((t) => t.id === "PROJ-1")!;
    const record: TaskRecord = {
      title: "Saved title", model: "deep", effort: "low", priority: "Low", labels: ["saved"], milestone: "m-99", dependencies: ["PROJ-8"],
      description: "Saved description", plan: "plan", notes: "notes", acceptanceCriteria: [], definitionOfDone: [],
    };

    expect(applyTaskRecord(before, record)).toMatchObject({
      title: "Saved title", model: "deep", effort: "low", assignee: before.assignee, labels: ["saved"], milestone: "m-99", dependencies: ["PROJ-8"],
    });
  });
});

describe("a Done task opened by id", () => {
  const pull = "https://github.com/trantor-org/trantor/pull/9601";
  const record = { references: [pull, "https://example.com/x"] } as unknown as TaskRecord;
  const card = (lane: string): KanbanTask => ({ ...task("PROJ-1", lane), prs: [] });

  it("takes the pull request its record cites, since the snapshot's Done entry carries none", () => {
    expect(withRecordPulls(card("done"), record, LIFECYCLE_ROLES).prs.map((p) => p.url)).toEqual([pull]);
  });

  it("leaves a task that is not Done as it was", () => {
    const open = card("ready");

    expect(withRecordPulls(open, record, LIFECYCLE_ROLES)).toBe(open);
  });
});

describe("the filters", () => {
  const card = (id: string, title: string, extra: Partial<KanbanTask> = {}): KanbanTask => ({ ...task(id, "ready"), title, ...extra });
  const tasks = [
    card("PROJ-2482", "Kanban filters", { labels: ["needs-review", "size-3"], assignee: "@alice", milestone: "m-12" }),
    card("PROJ-2483", "Guard verdict per move", { labels: ["size-5"], assignee: "@alice", milestone: "m-12" }),
    card("PROJ-9", "Human review of the needs list", { labels: ["kind-decide"], assignee: "@agent-deep-high", milestone: "m-9" }),
    card("PROJ-10", "Unowned chore", { labels: ["size-3"] }),
  ];
  const ids = (prefs: Partial<typeof NO_PREFS>) => view(tasks, { ...NO_PREFS, ...prefs }).columns.flatMap((c) => c.buckets.flatMap((b) => b.tasks.map((t) => t.id))).sort();

  it("show every task while nothing is set", () => {
    expect(ids({})).toEqual(["PROJ-10", "PROJ-2482", "PROJ-2483", "PROJ-9"]);
    expect(filtersActive(NO_PREFS)).toBe(false);
  });

  it("match a word against the id, the title and the labels, ignoring case", () => {
    expect(ids({ query: "2482" })).toEqual(["PROJ-2482"]);
    expect(ids({ query: "proj-10" })).toEqual(["PROJ-10"]);
    expect(ids({ query: "GUARD" })).toEqual(["PROJ-2483"]);
    expect(ids({ query: "size-3" })).toEqual(["PROJ-10", "PROJ-2482"]);
  });

  it.each(["https://claude.ai/code/session_01AbCdEfGh", "1491aced-f6da-42b1-9303-9c19adfcc87d"])("match a held session's nickname: %s", (session) => {
    const held = [...tasks, card("PROJ-11", "Held chore", { assignee: session })];
    const shown = view(held, { ...NO_PREFS, query: sessionNickname(session)! }).columns.flatMap((c) => c.buckets.flatMap((b) => b.tasks.map((t) => t.id)));
    expect(shown).toEqual(["PROJ-11"]);
  });

  it("limit a label: word to labels, so a title that says the same word does not match", () => {
    expect(ids({ query: "needs" })).toEqual(["PROJ-2482", "PROJ-9"]);
    expect(ids({ query: "label:needs" })).toEqual(["PROJ-2482"]);
    expect(ids({ query: "label:Needs-Review" })).toEqual(["PROJ-2482"]);
  });

  it("need every word of the bar to match", () => {
    expect(ids({ query: "kanban label:size-3" })).toEqual(["PROJ-2482"]);
    expect(ids({ query: "kanban label:size-5" })).toEqual([]);
    expect(ids({ query: "  label:size-3   " })).toEqual(["PROJ-10", "PROJ-2482"]);
  });

  it("filter by assignee, with null for any and an empty string for unassigned", () => {
    expect(ids({ assignee: "@alice" })).toEqual(["PROJ-2482", "PROJ-2483"]);
    expect(ids({ assignee: "" })).toEqual(["PROJ-10"]);
    expect(ids({ assignee: null })).toHaveLength(4);
  });

  it("filter by milestone, with an empty string for No milestone", () => {
    expect(ids({ milestone: "m-12" })).toEqual(["PROJ-2482", "PROJ-2483"]);
    expect(ids({ milestone: "" })).toEqual(["PROJ-10"]);
  });

  it("combine the bar and both menus, and move the counts with them", () => {
    const prefs = { ...NO_PREFS, query: "label:size", assignee: "@alice", milestone: "m-12" };
    const v = view(tasks, prefs);

    expect(ids(prefs)).toEqual(["PROJ-2482", "PROJ-2483"]);
    expect([v.shown, v.total]).toEqual([2, 4]);
    expect(filtersActive(prefs)).toBe(true);
  });

  it("apply to hidden items too: a hidden task stays out whatever the bar says", () => {
    expect(ids({ query: "2482", hiddenTasks: new Set(["PROJ-2482"]) })).toEqual([]);
  });

  it("list the assignees and milestones to choose from, busiest first, with unassigned and No milestone", () => {
    expect(assigneeOptions(tasks, LIFECYCLE_COLUMNS)).toEqual([
      { value: "@alice", count: 2 }, { value: "@agent-deep-high", count: 1 }, { value: "", count: 1 },
    ]);
    expect(milestoneOptions(tasks, LIFECYCLE_COLUMNS)).toEqual([{ value: "m-12", count: 2 }, { value: "m-9", count: 1 }, { value: "", count: 1 }]);
  });
});

describe("label suggestions", () => {
  const labelled = (id: string, labels: string[]): KanbanTask => ({ ...task(id, "ready"), labels });
  const tasks = [labelled("PROJ-1", ["needs-review", "size-3"]), labelled("PROJ-2", ["needs-review"]), labelled("PROJ-3", ["adr-needed", "size-3"])];

  it("offer the labels that contain the word being typed, most used first, with their counts", () => {
    expect(labelSuggestions(tasks, "need", LIFECYCLE_COLUMNS)).toEqual([{ label: "needs-review", count: 2 }, { label: "adr-needed", count: 1 }]);
    expect(labelSuggestions(tasks, "kanban need", LIFECYCLE_COLUMNS)).toEqual([{ label: "needs-review", count: 2 }, { label: "adr-needed", count: 1 }]);
  });

  it("read the word after label: and offer nothing for an empty or finished word", () => {
    expect(labelSuggestions(tasks, "label:size", LIFECYCLE_COLUMNS)).toEqual([{ label: "size-3", count: 2 }]);
    expect(labelSuggestions(tasks, "", LIFECYCLE_COLUMNS)).toEqual([]);
    expect(labelSuggestions(tasks, "need ", LIFECYCLE_COLUMNS)).toEqual([]);
    expect(labelSuggestions(tasks, "zzz", LIFECYCLE_COLUMNS)).toEqual([]);
  });

  it("write label:<name> in place of the word being typed, ready for the next word", () => {
    expect(applySuggestion("need", "needs-review")).toBe("label:needs-review ");
    expect(applySuggestion("kanban label:si", "size-3")).toBe("kanban label:size-3 ");
  });
});

describe("what holds the Waiting lane", () => {
  const dep = (id: string, lane: string, ...dependencies: string[]): KanbanTask => {
    const open = dependencies.filter((d) => !d.startsWith("DONE")).length;
    return { ...task(id, lane), dependencies, openDeps: open };
  };
  // A gate in Review holds a Waiting pivot, which holds two Waiting slices; one slice also waits on a Ready task
  const board = [
    dep("GATE", "review"), dep("PIVOT", "waiting", "GATE"), dep("S1", "waiting", "PIVOT"), dep("S2", "waiting", "PIVOT", "SIDE"),
    dep("SIDE", "ready"), dep("TIMED", "waiting"), dep("FREE", "waiting", "DONE-1"), dep("LATE", "in_progress", "GATE"), task("DONE-1", "done"),
  ];

  it("count every Waiting task behind a task, through other Waiting tasks, once each", () => {
    const counts = holdCounts(board, LIFECYCLE_ROLES);

    expect(counts.get("GATE")).toBe(3);
    expect(counts.get("PIVOT")).toBe(2);
    expect(counts.get("SIDE")).toBe(1);
    expect(counts.get("S1") ?? 0).toBe(0);
  });

  it("leave out a dependent that is not Waiting and a dependency that is Done", () => {
    const counts = holdCounts(board, LIFECYCLE_ROLES);

    expect(counts.get("DONE-1") ?? 0).toBe(0);
    expect(counts.get("TIMED") ?? 0).toBe(0);
  });

  it("rank the tasks at the bottom of the chains, most held first, leaving out a Waiting task that waits on open work", () => {
    expect(holders(board, LIFECYCLE_ROLES).map((h) => [h.task.id, h.holds])).toEqual([["GATE", 3], ["SIDE", 1]]);
  });

  it("count a Waiting task held only by its own Start Criteria as a holder of the tasks behind it", () => {
    const timed = [dep("TIMED", "waiting"), dep("AFTER", "waiting", "TIMED")];

    expect(holders(timed, LIFECYCLE_ROLES).map((h) => [h.task.id, h.holds])).toEqual([["TIMED", 1]]);
  });

  it("trace a task's chain: the Waiting tasks it holds and the open tasks it waits on, both transitively", () => {
    expect(chainOf(board, "PIVOT", LIFECYCLE_ROLES)).toEqual({ holds: new Set(["S1", "S2"]), waitsOn: new Set(["GATE"]) });
    expect(chainOf(board, "S2", LIFECYCLE_ROLES)).toEqual({ holds: new Set(), waitsOn: new Set(["PIVOT", "SIDE", "GATE"]) });
    expect(chainOf(board, "TIMED", LIFECYCLE_ROLES)).toEqual({ holds: new Set(), waitsOn: new Set() });
    const role = chainRole(board, "TIMED", LIFECYCLE_ROLES);
    expect([role("TIMED"), role("PIVOT")]).toEqual(["alone", undefined]);
    const pivot = chainRole(board, "PIVOT", LIFECYCLE_ROLES);
    expect([pivot("PIVOT"), pivot("S1"), pivot("GATE"), pivot("TIMED")]).toEqual(["self", "holds", "waits", undefined]);
  });

  it("stop at a dependency cycle instead of counting forever", () => {
    const cycle = [dep("A", "waiting", "B"), dep("B", "waiting", "A")];

    expect(holdCounts(cycle, LIFECYCLE_ROLES).get("A")).toBe(1);
    expect(holders(cycle, LIFECYCLE_ROLES)).toEqual([]);
  });
});

describe("why a task the Recent rail points at has no card in view", () => {
  const tasks = [task("PROJ-1", "ready", "m-12"), task("PROJ-2", "ready", "m-9"), task("PROJ-3", "archived")];
  const why = (id: string, prefs: Partial<typeof NO_PREFS> = {}) => whyHidden(tasks, LIFECYCLE_ROLES, { ...NO_PREFS, ...prefs }, id);

  it("is nothing for a card the board draws", () => {
    expect(why("PROJ-1")).toBeNull();
  });

  it("names a hidden task, a hidden milestone, the filters and a folded milestone, in that order", () => {
    expect(why("PROJ-1", { hiddenTasks: new Set(["PROJ-1"]), hiddenMilestones: new Set(["m-12"]) })).toBe("hidden");
    expect(why("PROJ-1", { hiddenMilestones: new Set(["m-12"]), query: "nothing" })).toBe("its milestone is hidden");
    expect(why("PROJ-1", { query: "nothing", folded: new Set(["m-12"]) })).toBe("filtered out");
    expect(why("PROJ-1", { assignee: "@bob" })).toBe("filtered out");
    expect(why("PROJ-1", { folded: new Set(["m-12"]) })).toBe("in a folded milestone");
  });

  it("says a task off every column, or off the board, has no card", () => {
    expect(why("PROJ-3")).toBe("not on the board");
    expect(why("PROJ-404")).toBe("not on the board");
  });
});

describe("Waiting stacks", () => {
  const wait = (id: string, milestone: string, ...dependencies: string[]): KanbanTask => ({ ...task(id, "waiting", milestone), dependencies, openDeps: dependencies.length });
  const waiting = (tasks: KanbanTask[], prefs = NO_PREFS) => column(view(tasks, prefs), "waiting").buckets;
  const stacks = (tasks: KanbanTask[], prefs = NO_PREFS) => waiting(tasks, prefs).flatMap((b) => b.stacks.map((s) => s.members.map((t) => t.id)));

  it("fold a Waiting task under the Waiting dependency in its bucket, the rest in chain depth then id order", () => {
    // a four-deep chain, entered out of order, with a sibling slice beside the second link
    const tasks = [wait("T-5", "m-1", "T-3"), wait("T-3", "m-1", "T-2"), wait("T-4", "m-1", "T-2"), wait("T-2", "m-1", "T-1"), wait("T-1", "m-1")];

    expect(stacks(tasks)).toEqual([["T-1", "T-2", "T-3", "T-4", "T-5"]]);
    expect(waiting(tasks)[0].stacks[0].top.id).toBe("T-1");
  });

  it("order ids by number, not text", () => {
    expect(stacks([wait("T-10", "m-1", "T-1"), wait("T-9", "m-1", "T-1"), wait("T-1", "m-1")])).toEqual([["T-1", "T-9", "T-10"]]);
  });

  it("stack a task with two Waiting blockers under the one that unblocks first, lowest chain depth then id, and name both on its card", () => {
    // T-4 waits on T-3 (depth 0) and T-2 (depth 1); T-5 waits on T-3 and T-1, both depth 0
    const tasks = [wait("T-1", "m-1"), wait("T-2", "m-1", "T-1"), wait("T-3", "m-1"), wait("T-4", "m-1", "T-2", "T-3"), wait("T-5", "m-1", "T-3", "T-1")];
    const bucket = waiting(tasks)[0];

    expect(stacks(tasks)).toEqual([["T-3", "T-4"], ["T-1", "T-2", "T-5"]]);
    expect(bucket.stacks[0].links.get("T-4")).toEqual(["T-2", "T-3"]);
    expect(bucket.stacks[1].links.get("T-5")).toEqual(["T-3", "T-1"]);
  });

  it("leave a task whose only open dependency is not Waiting, or is in another milestone, a stack of its own", () => {
    const tasks = [wait("T-1", "m-1", "R-1"), { ...task("R-1", "ready", "m-1") }, wait("T-2", "m-2", "T-3"), wait("T-3", "m-3")];

    expect(stacks(tasks)).toEqual([["T-3"], ["T-2"], ["T-1"]]);
  });

  it("build stacks from the visible cards, so a filtered-out or hidden task leaves its stack", () => {
    const tasks = [wait("T-1", "m-1"), wait("T-2", "m-1", "T-1"), wait("T-3", "m-1", "T-2")];

    expect(stacks(tasks, hideTask(NO_PREFS, "T-2"))).toEqual([["T-3"], ["T-1"]]);
    expect(stacks(tasks, { ...NO_PREFS, query: "T-3" })).toEqual([["T-3"]]);
  });

  it("re-form when a member moves out of Waiting, and leave the other lanes unstacked", () => {
    const tasks = [wait("T-1", "m-1"), wait("T-2", "m-1", "T-1"), wait("T-3", "m-1", "T-2")];
    const moved = tasks.map((t) => (t.id === "T-2" ? { ...t, lane: "ready" } : t));

    expect(stacks(moved)).toEqual([["T-3"], ["T-1"]]);
    expect(column(view(moved), "ready").buckets[0].stacks).toEqual([]);
  });

  it("find the stack a task sits in, only when it has company", () => {
    const l = view([wait("T-1", "m-1"), wait("T-2", "m-1", "T-1"), wait("T-3", "m-1")]);

    expect(stackOf(l, "T-2")?.members.map((t) => t.id)).toEqual(["T-1", "T-2"]);
    expect(stackOf(l, "T-3")).toBeUndefined();
  });

  it("stop at a dependency cycle instead of recursing forever", () => {
    expect(stacks([wait("T-1", "m-1", "T-2"), wait("T-2", "m-1", "T-1")]).flat().sort()).toEqual(["T-1", "T-2"]);
  });
});

describe("Waiting cards linked to a blocker in another milestone", () => {
  const wait = (id: string, milestone: string, ...dependencies: string[]): KanbanTask => ({ ...task(id, "waiting", milestone), dependencies, openDeps: dependencies.length });
  const cross = (tasks: KanbanTask[], prefs = NO_PREFS) => [...view(tasks, prefs).cross].map(([id, held]) => [id, held.map((t) => t.id)]);

  it("map a Waiting task to its Waiting dependencies in other milestones, which do not stack", () => {
    const tasks = [wait("T-1", "m-1"), wait("T-2", "m-2", "T-1"), wait("T-3", "m-2", "T-1")];

    expect(cross(tasks)).toEqual([["T-2", ["T-1"]], ["T-3", ["T-1"]]]);
    expect(column(view(tasks), "waiting").buckets.flatMap((b) => b.stacks).every((s) => s.members.length === 1)).toBe(true);
  });

  it("leave a same-milestone blocker to the stack, and a blocker that is not Waiting to the Held by strip", () => {
    const tasks = [wait("T-1", "m-1"), wait("T-2", "m-1", "T-1"), task("T-3", "in_progress", "m-2"), wait("T-4", "m-1", "T-3")];

    expect(cross(tasks)).toEqual([]);
  });

  it("link a stacked task to its other-milestone blocker too, and list every such blocker", () => {
    const tasks = [wait("T-1", "m-1"), wait("T-2", "m-2"), wait("T-3", "m-2", "T-2", "T-1"), wait("T-4", "m-3", "T-1", "T-2")];

    expect(cross(tasks)).toEqual([["T-3", ["T-1"]], ["T-4", ["T-1", "T-2"]]]);
    expect(stackOf(view(tasks), "T-3")?.members.map((t) => t.id)).toEqual(["T-2", "T-3"]);
  });

  it("draw only the visible blockers, so a hidden or filtered-out blocker leaves no link", () => {
    const tasks = [wait("T-1", "m-1"), wait("T-2", "m-2", "T-1")];

    expect(cross(tasks, hideTask(NO_PREFS, "T-1"))).toEqual([]);
    expect(cross(tasks, { ...NO_PREFS, query: "T-2" })).toEqual([]);
    expect(cross(tasks, { ...NO_PREFS, query: "T-1" })).toEqual([]);
  });

  it("follow a blocker that leaves Waiting, which is then no longer linked", () => {
    const tasks = [wait("T-1", "m-1"), wait("T-2", "m-2", "T-1")];

    expect(cross(tasks.map((t) => (t.id === "T-1" ? { ...t, lane: "ready" } : t)))).toEqual([]);
  });
});

describe("the milestone outline", () => {
  it("lists each open milestone with its done and total by milestone number, and leaves out finished milestones and tasks with none", () => {
    const tasks = [
      task("T-1", "done", "m-1"), task("T-2", "ready", "m-1"),
      task("T-3", "done", "m-2"), task("T-4", "done", "m-2"),
      task("T-5", "ready", "m-3"), task("T-6", "review", "m-3"), task("T-7", "waiting", "m-3"),
      task("T-8", "ready", "m-4"), task("T-9", "done", "m-4"),
      task("T-10", "ready"),
    ];

    expect(milestoneOutline(tasks, LIFECYCLE_ROLES)).toEqual([
      { milestone: "m-1", done: 1, total: 2 },
      { milestone: "m-3", done: 0, total: 3 },
      { milestone: "m-4", done: 1, total: 2 },
    ]);
  });

  it("counts a completed task that has left the Board as done, so finishing one raises the numerator and keeps the total", () => {
    const tasks = [task("T-1", "ready", "m-10"), task("T-2", "done", "m-10"), task("T-3", "ready", "m-9")];
    const settled = { "m-10": 2, "m-8": 1 };

    expect(milestoneOutline(tasks, LIFECYCLE_ROLES, settled)).toEqual([
      { milestone: "m-9", done: 0, total: 1 },
      { milestone: "m-10", done: 3, total: 4 },
    ]);
  });
});

describe("the Done lane", () => {
  const done = [task("T-1", "done", "m-1"), task("T-2", "done", "m-1"), task("T-3", "ready", "m-1")];

  it("draws no column and no card for a Done task, and counts only what it draws", () => {
    const v = view(done);

    expect(v.columns.map((c) => c.id)).not.toContain("done");
    expect(v.columns.flatMap((c) => c.buckets).flatMap((b) => b.tasks.map((t) => t.id))).toEqual(["T-3"]);
    expect([v.shown, v.total]).toEqual([1, 1]);
  });

  it("names a Done task as Done when asked why it has no card", () => {
    expect(whyHidden(done, LIFECYCLE_ROLES, NO_PREFS, "T-1")).toBe("Done");
    expect(whyHidden(done, LIFECYCLE_ROLES, NO_PREFS, "T-9")).toBe("not on the board");
  });

  it("names a missing task as off the board even when the roles name no Done lane", () => {
    expect(whyHidden(done, { ...LIFECYCLE_ROLES, done: undefined }, NO_PREFS, "T-9")).toBe("not on the board");
  });

  it("counts the cards in the drawn columns, not the Done or Proposed ones", () => {
    const roles = { ...LIFECYCLE_ROLES, proposed: "proposed" };

    expect(boardCount([...done, task("T-7", "proposed")], roles)).toBe(1);
  });

  it("leaves a Done task in its milestone's done and total", () => {
    expect(milestoneOutline(done, LIFECYCLE_ROLES)).toEqual([{ milestone: "m-1", done: 2, total: 3 }]);
  });
});

describe("prReadState", () => {
  const read = (over: Partial<Pull> = {}): Pull => ({ number: 7, repo: "o/r", url: "https://github.com/o/r/pull/7", checks: "pass", merged: false, merge_sha: null, merged_at: null, threads: 0, stale: false, ...over });
  const unread = (): Pull => ({ ...read({ checks: "none" }), stale: true });

  it("gives an unread citation as not read yet with its reason, never as a failed read or no checks", () => {
    const state = prReadState(unread());

    expect(state).toEqual({ read: false, label: "not read yet", reason: "no read since it was cited" });
    expect(JSON.stringify(state)).not.toMatch(/stale|failed|none/);
  });

  it("gives a read pull request its state, check result and unread review count", () => {
    expect(prReadState(read({ checks: "failing", threads: 2 }))).toEqual({ read: true, state: "open", checks: "failing", unreviewed: 2 });
    expect(prReadState(read({ merged: true }))).toEqual({ read: true, state: "merged", checks: "pass", unreviewed: 0 });
  });

  it("reads a closed pull request as closed and a merged one as merged, whatever its checks say", () => {
    expect(prReadState(read({ closed: true, checks: "pass" }))).toMatchObject({ state: "closed" });
    expect(prReadState(read({ merged: true, closed: true, checks: "failing" }))).toMatchObject({ state: "merged" });
  });
});

describe("a Done task the snapshot leaves out", () => {
  const record = { title: "An older task", status: "Done", model: "deep" as const, effort: "low" as const, priority: "", labels: ["l"], milestone: "m-1", dependencies: ["TASK-1"], description: "d", plan: "", notes: "", acceptanceCriteria: [], definitionOfDone: [], references: ["https://github.com/o/r/pull/7", "https://example.com/doc"] };

  it("is drawn from its record in the Done lane with no move to offer", () => {
    const task = offBoardTask("TASK-9", record, LIFECYCLE_ROLES);
    expect(task).toMatchObject({ id: "TASK-9", title: "An older task", lane: LIFECYCLE_ROLES.done, milestone: "m-1", labels: ["l"], dependencies: ["TASK-1"], moves: {} });
  });

  it("cites the pull requests among its references, and no other link", () => {
    expect(offBoardTask("TASK-9", record, LIFECYCLE_ROLES)?.prs.map((p) => [p.repo, p.number, p.stale])).toEqual([["o/r", 7, true]]);
  });

  it("counts a task in the completed lane as Done", () => {
    expect(offBoardTask("TASK-9", { ...record, status: "Completed" }, LIFECYCLE_ROLES)?.lane).toBe(LIFECYCLE_ROLES.done);
  });

  it("is nothing for a record that is not Done", () => {
    expect(offBoardTask("TASK-9", { ...record, status: "In Progress" }, LIFECYCLE_ROLES)).toBeNull();
    expect(offBoardTask("TASK-9", { ...record, status: undefined }, LIFECYCLE_ROLES)).toBeNull();
  });
});

describe("climb", () => {
  const st = (id: string, final = false) => ({ id, name: id, initial: false, final });
  type Session = { task: string; state: string; active: number };
  type Link = [state: string, machine: string];
  const flow = (name: string, states: string[], agents: Session[] = [], links: Link[] = []) =>
    ({ name, machine: { states: [...states.map((s) => st(s)), st("done", true)], transitions: [], submachines: links.map(([state, machine]) => ({ parent: name, state, machine })) }, agents });
  const sky = (on: Record<string, Session[]>) => ({
    board: flow("board", ["in_progress", "review"], [], [["in_progress", "in-progress"], ["in_progress", "ci"], ["review", "ci"]]),
    flows: {
      "in-progress": flow("in-progress", ["build", "deliver", "review_fix"], on["in-progress"], [["build", "build"], ["deliver", "deliver"], ["deliver", "triaging"], ["review_fix", "review_fix"]]),
      build: flow("build", ["worktree_ready", "red_proven", "green"], on.build),
      deliver: flow("deliver", ["start", "pushed", "ready"], on.deliver, [["ready", "ci"]]),
      review_fix: flow("review_fix", ["triage", "fixed"], on.review_fix),
      ci: flow("ci", ["pending", "pass"], on.ci, [["pass", "verify"]]),
      verify: flow("verify", ["merged", "applied"], on.verify),
      harness: flow("harness", ["active", "stopped"], on.harness),
    },
  }) as unknown as Sky;
  const ip = (task: string, state: string, active = 1) => ({ "in-progress": [{ task, state, active }] });

  it("lands on the machine and step the server's task view reports, for each task of the shared phase cases", () => {
    const cases = phaseCases as unknown as { machines: Record<string, { links: Link[]; rows: Session[] }>; expect: Record<string, { machine: string | null; state: string | null }> };
    const s = {
      board: flow("board", ["in_progress"], [], [["in_progress", "in-progress"]]),
      flows: Object.fromEntries(Object.entries(cases.machines).map(([name, m]) => [name, flow(name, [], m.rows, m.links)])),
    } as unknown as Sky;

    const seen = Object.fromEntries(Object.keys(cases.expect).map((id) => [id, { machine: climb(s, id)?.chain[0] ?? null, state: climb(s, id)?.state ?? null }]));

    expect(seen).toEqual(Object.fromEntries(Object.entries(cases.expect).map(([id, e]) => [id, { machine: e.machine, state: e.state }])));
  });

  it("names a task in a phase by that phase and its step over the phase's states", () => {
    const at = climb(sky({ ...ip("PROJ-1", "build"), build: [{ task: "PROJ-1", state: "red_proven", active: 9 }] }), "PROJ-1");
    expect(at).toEqual({ chain: ["build"], state: "red_proven", at: 9, track: [st("worktree_ready"), st("red_proven"), st("green"), st("done", true)] });
  });

  it("takes a task's newest row in a phase machine, the first of two rows at the same step time, and no other task's", () => {
    const rows = [
      { task: "PROJ-1", state: "worktree_ready", active: 4 },
      { task: "PROJ-9", state: "green", active: 99 },
      { task: "PROJ-1", state: "green", active: 7 },
      { task: "PROJ-1", state: "red_proven", active: 7 },
    ];
    expect(climb(sky({ ...ip("PROJ-1", "build"), build: rows }), "PROJ-1")).toMatchObject({ chain: ["build"], state: "green", at: 7 });
  });

  it("names the skill the link opening its phase declares", () => {
    const s = sky({ ...ip("PROJ-2", "build"), build: [{ task: "PROJ-2", state: "green", active: 9 }] });
    (s.flows["in-progress"].machine.submachines ?? [])[0].skill = "tdd";
    expect(climb(s, "PROJ-2")).toMatchObject({ chain: ["build"], skill: "tdd" });
  });

  it("takes the phase with the newest row for a task with phase rows and no In Progress row", () => {
    const rows = { build: [{ task: "PROJ-6", state: "green", active: 7 }], deliver: [{ task: "PROJ-6", state: "pushed", active: 9 }] };
    expect(climb(sky({ build: rows.build }), "PROJ-6")).toMatchObject({ chain: ["build"], state: "green", at: 7 });
    expect(climb(sky(rows), "PROJ-6")).toMatchObject({ chain: ["deliver"], state: "pushed", at: 9 });
  });

  it("takes the phase with the newest row when the In Progress row names a phase with no row", () => {
    const at = climb(sky({ ...ip("PROJ-7", "review_fix", 2), deliver: [{ task: "PROJ-7", state: "pushed", active: 9 }] }), "PROJ-7");
    expect(at).toMatchObject({ chain: ["deliver"], state: "pushed" });
  });

  it("chains a submachine after the phase when the phase's step declares it, outermost first", () => {
    const at = climb(sky({
      ...ip("PROJ-2", "deliver"),
      deliver: [{ task: "PROJ-2", state: "ready", active: 4 }],
      ci: [{ task: "PROJ-2", state: "pass", active: 5 }],
      verify: [{ task: "PROJ-2", state: "applied", active: 6 }],
    }), "PROJ-2");
    expect(at?.chain).toEqual(["deliver", "ci", "verify"]);
    expect(at?.track?.map((s) => s.id)).toEqual(["merged", "applied", "done"]);
  });

  it("keeps the phase step its task holds over a newer row of a machine that step does not declare", () => {
    const at = climb(sky({
      ...ip("PROJ-5", "deliver", 3),
      deliver: [{ task: "PROJ-5", state: "pushed", active: 4 }],
      build: [{ task: "PROJ-5", state: "green", active: 50 }],
      review_fix: [{ task: "PROJ-5", state: "triage", active: 51 }],
      ci: [{ task: "PROJ-5", state: "pass", active: 52 }],
      verify: [{ task: "PROJ-5", state: "merged", active: 53 }],
    }), "PROJ-5");
    expect(at).toMatchObject({ chain: ["deliver"], state: "pushed", at: 4 });
  });

  it("follows the In Progress step to the phase that step declares, whatever another phase's row says", () => {
    const at = climb(sky({
      ...ip("PROJ-6", "review_fix", 30),
      build: [{ task: "PROJ-6", state: "green", active: 40 }],
      deliver: [{ task: "PROJ-6", state: "pushed", active: 20 }],
      review_fix: [{ task: "PROJ-6", state: "triage", active: 31 }],
    }), "PROJ-6");
    expect(at).toMatchObject({ chain: ["review_fix"], state: "triage" });
  });

  it("takes the newest session among the machines one step declares", () => {
    const s = sky({ ...ip("PROJ-7", "deliver"), deliver: [{ task: "PROJ-7", state: "start", active: 2 }] });
    s.flows.triaging = { ...(s.flows["in-progress"] as object), name: "triaging", agents: [{ task: "PROJ-7", state: "fixed", active: 9 }] } as never;
    expect(climb(s, "PROJ-7")).toMatchObject({ chain: ["triaging"], state: "fixed" });
  });

  it("skips a skill session's machine no step declares, however new its session", () => {
    const at = climb(sky({ ...ip("PROJ-8", "build"), build: [{ task: "PROJ-8", state: "green", active: 10 }], harness: [{ task: "PROJ-8", state: "stopped", active: 40 }] }), "PROJ-8");
    expect(at).toMatchObject({ chain: ["build"], state: "green" });
    expect(climb(sky({ harness: [{ task: "PROJ-9", state: "active", active: 1 }] }), "PROJ-9")).toBeNull();
  });

  it("stops at a machine already on the chain when a declaration links back to it", () => {
    const s = sky({ ...ip("PROJ-10", "deliver"), deliver: [{ task: "PROJ-10", state: "ready", active: 2 }], ci: [{ task: "PROJ-10", state: "pass", active: 3 }] });
    s.flows.ci.machine.submachines = [{ parent: "ci", state: "pass", machine: "deliver" }, { parent: "ci", state: "pass", machine: "in-progress" }] as never;
    expect(climb(s, "PROJ-10")).toMatchObject({ chain: ["deliver", "ci"], state: "pass" });
  });

  it("gives no track to a task in no phase: none at all, or only in the In Progress machine itself", () => {
    expect(climb(sky({}), "PROJ-3")).toBeNull();
    expect(climb(sky(ip("PROJ-4", "build")), "PROJ-4")).toBeNull();
  });
});

describe("byId", () => {
  it("orders ids by prefix, then by number rather than text", () => {
    expect(["TASK-10", "PROP-3", "TASK-9", "TASK-1"].sort(byId)).toEqual(["PROP-3", "TASK-1", "TASK-9", "TASK-10"]);
    expect(byId("TASK-9", "TASK-9")).toBe(0);
  });

  it("orders a subtask after its parent and before the next number", () => {
    expect(["TASK-10.1", "TASK-2.10", "TASK-10", "TASK-2", "TASK-2.2"].sort(byId)).toEqual(["TASK-2", "TASK-2.2", "TASK-2.10", "TASK-10", "TASK-10.1"]);
  });
});

describe("storedPhase", () => {
  const flows = { deliver: { name: "deliver", machine: { states: [{ id: "start", name: "start", initial: true, final: false }, { id: "pushed", name: "pushed", initial: false, final: true }], transitions: [] }, agents: [] } } as unknown as Sky["flows"];
  const task = (extra: Partial<RawTask>): RawTask => ({ id: "PROJ-1", title: "", state: "in_progress", entered: 40, ...extra }) as RawTask;
  const skill = { name: "deliver", states: ["start", "lint_green", "pushed"], current: "start" };

  it("draws a working card's phase from the phase, substate and skill its row stores, over its skill machine's drawn states", () => {
    expect(storedPhase(flows, task({ skill, stored: { phase: "deliver", substate: "pushed" } }))).toEqual({ chain: ["deliver"], state: "pushed", at: 40, track: flows.deliver.machine.states, skill: undefined });
  });

  it("lays the skill's own states out as the track when its machine is not drawn", () => {
    const at = storedPhase({}, task({ skill: { ...skill, current: "lint_green" }, stored: { phase: "deliver", substate: "lint_green" } }));
    expect(at?.track.map((s) => [s.id, s.final])).toEqual([["start", false], ["lint_green", false], ["pushed", true]]);
    expect(at?.state).toBe("lint_green");
  });

  it("gives no phase to a task its row holds in none", () => {
    expect(storedPhase(flows, task({}))).toBeNull();
    expect(storedPhase(flows, task({ stored: { phase: null, substate: null } }))).toBeNull();
  });
});
