import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { KEEP_DEFAULT, type BoardKeeps } from "../shared/boardKeep";
import {
  countOn,
  countText,
  HOUR,
  hosted,
  merge,
  Moves,
  onMachine,
  stale,
  stateCount,
  todayCount,
  TRAVEL,
} from "./sky";
import type { Machine, RawTask, Snapshot } from "../api";
import { setTaskPrefix } from "../api/taskPrefix";
import { LIFECYCLE_ROLES } from "../tests/lifecycleRoles";

const machine = (ids: string[], extra: Partial<Machine> = {}) => ({
  states: ids.map((id, i) => ({ id, name: id.replace(/_/g, " "), initial: i === 0, final: false })),
  transitions: [],
  ...extra,
});
const task = (id: string, state: string): RawTask => ({
  id,
  title: id,
  state,
  model: "deep",
  labels: [],
  description: `about ${id}`,
});
const placed = (id: string, trail: [string, string, number][]): RawTask => ({
  id,
  title: id,
  state: trail.at(-1)![0],
  model: "",
  task: id,
  steps: trail.length,
  trail: trail.map(([state, event, at]) => ({ state, event, at })),
});
const snap = (
  now: number,
  tasks: RawTask[],
  machineTasks: RawTask[],
  finishedOn = "2026-09-30T20:00:00Z",
): Snapshot => ({
  graphs: ["board", "in-progress", "triaging-cr-reviews", "auditing-docs", "runs"],
  flows: [
    {
      name: "board",
      agents: tasks,
      machine: machine(["ready", "in_progress", "review"], {
        transitions: [{ source: "ready", target: "in_progress", event: "CLAIM" }],
        submachines: [{ state: "in_progress", machine: "in-progress", exits: {}, parent: "board", when: "" }],
        launches: {
          "board-scheduler": { skill: "starting-tasks", machine: "in-progress" },
          "weekly-code-audit": { skill: "auditing-code", machine: null },
        },
        writers: { CLAIM: [{ actor: "board-scheduler", trigger: "temporal" }] },
      }),
    },
    {
      name: "in-progress",
      agents: machineTasks,
      machine: machine(["worktree_ready", "pr_opened"], {
        submachines: [
          {
            state: "pr_opened",
            machine: "triaging-cr-reviews",
            exits: {},
            parent: "in-progress",
            when: "a PR is open",
          },
        ],
      }),
    },
    { name: "triaging-cr-reviews", agents: [], machine: machine(["fetch"]) },
  ],
  dags: [
    {
      name: "board-scheduler",
      status: "succeeded",
      runId: "r",
      startedOn: "",
      finishedOn,
      schedule: [],
      rerun: null,
      startUrl: "",
      steps: [],
    },
  ],
  domains: [{ name: "Board", dags: [{ name: "board-scheduler" }, { name: "worktree-reap" }] }],
  cues: [{ dag: "apply-on-merge", event: "MERGED", state: "done", on: "each merge to main" }],
  settled: {},
  error: null,
  now,
});

describe("the sky", () => {
  it("shows the ci machine under its one state only that state's tasks", () => {
    const base = snap(5000, [task("PROJ-1", "review"), task("PROJ-2", "in_progress")], []);
    base.flows[0].machine.submachines!.push({
      state: "in_progress",
      machine: "ci",
      exits: {},
      parent: "board",
      when: "",
    });
    base.flows.push({
      name: "ci",
      agents: [
        { ...task("PROJ-1", "passing"), task: "PROJ-1" },
        { ...task("PROJ-2", "passing"), task: "PROJ-2" },
      ],
      machine: machine(["passing"]),
    });

    expect(hosted(merge(base, 0), "ci", "in_progress").map((a) => a.id)).toEqual(["PROJ-2"]);
  });
  it("never reads a Review task's line from a ci machine no link opens under Review", () => {
    const base = snap(5000, [task("PROJ-1", "review"), task("PROJ-2", "in_progress")], []);
    base.roles = LIFECYCLE_ROLES;
    const row = (id: string, at: number) => ({ ...task(id, "passing"), task: id, active: at });
    base.flows.push(
      { name: "harness", agents: [row("PROJ-1", 10), row("PROJ-2", 10)], machine: machine(["passing"]) },
      { name: "ci", agents: [row("PROJ-1", 20), row("PROJ-2", 20)], machine: machine(["passing"]) },
    );
    base.flows[0].machine.submachines!.push({
      state: "in_progress",
      machine: "ci",
      exits: {},
      parent: "board",
      when: "",
    });

    const { latest } = merge(base, 0);

    expect([latest["PROJ-1"].flow, latest["PROJ-2"].flow]).toEqual(["harness", "ci"]);
  });

  it("puts each task created since midnight on the starting state and each settled since midnight on where it settled", () => {
    const midnight = 1000,
      base = snap(5000, [], []),
      board = base.flows[0];
    board.machine.states.push(
      { id: "completed", name: "completed", initial: false, final: true },
      { id: "archived", name: "archived", initial: false, final: true },
    );
    board.agents = [
      { ...task("PROJ-1", "review"), effort: "max", created: 1500 },
      { ...task("PROJ-2", "ready"), created: 900 },
    ];
    base.settled = {
      "PROJ-3": { state: "completed", at: 1200, created: 1100, title: "shipped", model: "deep", effort: "low" },
      "PROJ-4": { state: "archived", at: 1300, created: 10, title: "dropped", model: "" },
      "PROJ-5": { state: "completed", at: 999, created: 10, title: "yesterday", model: "" },
    };

    const today = merge(base, midnight).today;

    const ids = (sid: string) => (today[sid] ?? []).map((a) => [a.id, a.title, a.state, a.today]);
    expect(ids("ready")).toEqual([
      ["PROJ-1", "PROJ-1", "ready", true],
      ["PROJ-3", "shipped", "ready", true],
    ]);
    expect(ids("completed")).toEqual([["PROJ-3", "shipped", "completed", true]]);
    expect(ids("archived")).toEqual([["PROJ-4", "dropped", "archived", true]]);
    expect(Object.keys(today).sort()).toEqual(["archived", "completed", "ready"]);
    // the panel a dot opens shows the effort beside the model
    expect(today.ready.map((a) => a.effort)).toEqual(["max", "low"]);
  });
  it("counts a task still in a final lane by when it entered it, as a board whose final state keeps its tasks does", () => {
    const base = snap(
      5000,
      [
        { ...task("PROJ-1", "completed"), entered: 1500 },
        { ...task("PROJ-2", "completed"), entered: 900 },
      ],
      [],
    );
    base.flows[0].machine.states.push({ id: "completed", name: "completed", initial: false, final: true });

    expect((merge(base, 1000).today.completed ?? []).map((a) => a.id)).toEqual(["PROJ-1"]);
  });
  it("counts a starting or terminal state by the day's arrivals and any other by the tasks in it", () => {
    const base = snap(5000, [{ ...task("PROJ-1", "review"), created: 1500 }, task("PROJ-2", "review")], []);
    base.flows[0].machine.states.push({ id: "completed", name: "completed", initial: false, final: true });
    base.settled = { "PROJ-3": { state: "completed", at: 1200, created: 10, title: "shipped", model: "" } };
    const S = merge(base, 1000);

    expect(["ready", "review", "completed"].map((sid) => stateCount(S, sid))).toEqual([1, 2, 1]);
  });
  it("counts a starting state by the day's arrivals alone, leaving out a task in its lane that did not arrive today", () => {
    const base = snap(
      5000,
      [
        { ...task("PROJ-1", "ready"), created: 1500 },
        { ...task("PROJ-2", "ready"), created: 10 },
      ],
      [],
    );

    expect(stateCount(merge(base, 1000), "ready")).toBe(1);
  });
  it("gives a flow two Board states open each state only the tasks whose Board task sits there, reading the Board once however often it is asked", () => {
    const base = snap(
      5000,
      [task("PROJ-1", "in_progress"), task("PROJ-2", "review")],
      [placed("PROJ-1", [["worktree_ready", "w", 1]]), placed("PROJ-2", [["pr_opened", "p", 2]])],
    );
    base.flows[0].machine.submachines!.push({
      state: "review",
      machine: "in-progress",
      exits: {},
      parent: "board",
      when: "",
    });
    const S = merge(base, 1000),
      agents = S.board.agents;
    let reads = 0;
    Object.defineProperty(S.board, "agents", { get: () => (reads++, agents) });

    const at = (state: string) => hosted(S, "in-progress", state).map((a) => a.id);
    expect([at("in_progress"), at("review"), at("in_progress"), at("ready")]).toEqual([
      ["PROJ-1"],
      ["PROJ-2"],
      ["PROJ-1"],
      [],
    ]);
    expect(hosted(S, "in-progress").map((a) => a.id)).toEqual(["PROJ-1", "PROJ-2"]);
    expect(reads).toBe(1);
  });
  it("counts a terminal state's arrivals already in its lane once, on a lane of many tasks", () => {
    const lane = Array.from({ length: 50 }, (_, i) => ({
      ...task(`PROJ-${i}`, "completed"),
      entered: i % 2 ? 1500 : 10,
    }));
    const base = snap(5000, lane, []);
    base.flows[0].machine.states.push({ id: "completed", name: "completed", initial: false, final: true });
    base.settled = { "PROJ-99": { state: "completed", at: 1200, created: 10, title: "shipped", model: "" } };

    expect(stateCount(merge(base, 1000), "completed")).toBe(51);
  });
  it("adds the tasks archived today to the final state's count and leaves the Done state's count alone", () => {
    const base = snap(5000, [], []);
    base.flows[0].machine.states.push({ id: "completed", name: "completed", initial: false, final: true });
    base.roles = LIFECYCLE_ROLES;
    base.archived_today = 3;
    base.settled = { "PROJ-99": { state: "completed", at: 1200, created: 10, title: "shipped", model: "" } };
    const sky = merge(base, 1000);

    expect([
      sky.archivedToday,
      stateCount(sky, "completed"),
      todayCount(sky, "completed"),
      stateCount(sky, "done"),
    ]).toEqual([3, 4, 4, 0]);
  });
  it("reads a starting or terminal state's count as the day's, saying how many it holds when some did not arrive today", () => {
    expect([countText(5), countText(4, 4), countText(6, 4), countText(0, 0)]).toEqual([
      "5",
      "4 today",
      "6 · 4 today",
      "0 today",
    ]);
  });

  it("reads the relationships the drawing needs from the Board snapshot", () => {
    const S = merge(snap(1000, [task("PROJ-1", "ready")], []));

    expect(S.launches).toEqual([
      { dag: "board-scheduler", skill: "starting-tasks", machine: "in-progress" },
      { dag: "weekly-code-audit", skill: "auditing-code", machine: null },
    ]);
    expect(S.subs).toEqual({ in_progress: ["in-progress", "auditing-docs"] });
  });
});

describe("a task's step", () => {
  const session = (task: string, state: string, active: number): RawTask => ({
    id: `--`,
    title: "t",
    state,
    model: "",
    task,
    active,
  });
  const phased = (inProgress: RawTask[], deliver: RawTask[], harness: RawTask[]) => {
    const base = snap(5000, [task("PROJ-1", "in_progress")], []);
    base.flows[1] = {
      name: "in-progress",
      agents: inProgress,
      machine: machine(["build", "deliver"], {
        submachines: [{ state: "deliver", machine: "deliver", exits: {}, parent: "in-progress", when: "" }],
      }),
    };
    base.flows.push(
      { name: "deliver", agents: deliver, machine: machine(["committed", "pushed"]) },
      { name: "harness", agents: harness, machine: machine(["idle", "active", "stopped"]) },
    );
    return merge(base);
  };

  it("is the deliver step it holds at pushed when the harness session row is newer", () => {
    const sky = phased(
      [session("PROJ-1", "deliver", 100)],
      [session("PROJ-1", "pushed", 200)],
      [session("PROJ-1", "active", 300)],
    );

    expect(sky.steps["PROJ-1"]).toEqual({ flow: "deliver", state: "pushed", at: 200 });
  });

  it("is the phase it holds in the In Progress machine when no deeper machine has a row, and none for a harness row alone", () => {
    const sky = phased([session("PROJ-1", "deliver", 100)], [], [session("PROJ-1", "active", 300)]);

    expect(sky.steps["PROJ-1"]).toEqual({ flow: "in-progress", state: "deliver", at: 100 });
    expect(phased([], [], [session("PROJ-1", "active", 300)]).steps["PROJ-1"]).toBeUndefined();
  });

  it("is the newest linked machine's step when the In Progress machine holds no row for it, the harness row older or newer", () => {
    const sky = phased([], [session("PROJ-1", "pushed", 200)], [session("PROJ-1", "active", 300)]);

    expect(sky.steps["PROJ-1"]).toEqual({ flow: "deliver", state: "pushed", at: 200 });
  });
});

describe("the rows counted on a machine", () => {
  beforeEach(() => setTaskPrefix("PROJ"));
  afterEach(() => setTaskPrefix("TASK"));

  it("are the tasks its screen draws: a row whose task has left the Board is not counted", () => {
    const rows = ["PROJ-8", "PROJ-9"].map((id) => placed(id, [["worktree_ready", "WORKTREE_READY", 900]]));
    expect(countOn(merge(snap(1000, [task("PROJ-9", "in_progress")], rows)), "in-progress", "in_progress")).toBe(1);
  });

  describe("that runs of no Board task sit on", () => {
    const flow = "triaging-cr-reviews",
      on = (...ids: string[]) => {
        const base = snap(1000, [task("PROJ-9", "in_progress")], []);
        base.flows.find((f) => f.name === flow)!.agents = ids.map((id) => placed(id, [["fetch", "FETCH", 900]]));
        return merge({ ...base, run_totals: { [flow]: 3 } });
      };

    it("are each run and each task on the Board, and no task that has left it", () => {
      const sky = on("alert-1", "alert-2", "alert-3", "PROJ-8", "PROJ-9");

      expect(onMachine(sky, flow, "in_progress").map((a) => a.id)).toEqual(["alert-1", "alert-2", "alert-3", "PROJ-9"]);
      expect(countOn(sky, flow, "in_progress")).toBe(4);
    });

    it("count the server's runs while the page holds only the open tasks' rows", () => {
      expect([countOn(on("PROJ-9"), flow), countOn(on("PROJ-9"), flow, "in_progress")]).toEqual([4, 4]);
    });
  });
});

describe("a machine's tasks", () => {
  it("carry the Board's title, model, effort and labels beside the place the machine gave them", () => {
    const board = {
      ...task("PROJ-1", "in_progress"),
      title: "Draw tasks",
      model: "deep",
      effort: "low",
      labels: ["kind-execute"],
      dependencies: ["PROJ-0"],
      prs: ["https://github.com/o/r/pull/7"],
    };
    const S = merge(snap(1000, [board], [placed("PROJ-1", [["worktree_ready", "WORKTREE_READY", 900]])]));

    const [t] = S.flows["in-progress"].agents;

    expect([t.state, t.steps, t.title, t.model, t.effort, t.labels, t.dependencies, t.prs]).toEqual([
      "worktree_ready",
      1,
      "Draw tasks",
      "deep",
      "low",
      ["kind-execute"],
      ["PROJ-0"],
      ["https://github.com/o/r/pull/7"],
    ]);
  });

  it("stay as the machine placed them when the Board has no such task", () => {
    const S = merge(snap(1000, [], [placed("PROJ-9", [["worktree_ready", "WORKTREE_READY", 900]])]));

    expect(S.flows["in-progress"].agents[0]).toMatchObject({ id: "PROJ-9", title: "PROJ-9", state: "worktree_ready" });
  });
});

describe("the moves", () => {
  it("plays no step from before the page loaded", () => {
    const m = new Moves();

    m.observe(
      merge(
        snap(
          30_000,
          [task("PROJ-1", "in_progress")],
          [
            placed("PROJ-1", [
              ["worktree_ready", "WORKTREE_READY", 100],
              ["pr_opened", "PR_OPENED", 29_999],
            ]),
          ],
        ),
      ),
      30_005,
    );

    expect(m.events).toEqual([]);
  });

  it("plays each new step when it is seen, one travel after the last, so a burst between snapshots still draws", () => {
    const m = new Moves();
    m.observe(merge(snap(1000, [], [placed("PROJ-1", [["worktree_ready", "WORKTREE_READY", 900]])])), 1000);

    m.observe(
      merge(
        snap(
          1004,
          [],
          [
            placed("PROJ-1", [
              ["worktree_ready", "WORKTREE_READY", 900],
              ["pr_opened", "PR_OPENED", 1001],
              ["worktree_ready", "FIX", 1002],
            ]),
          ],
        ),
      ),
      1004,
    );

    expect(m.events.map((e) => [e.at, e.from, e.to, e.event])).toEqual([
      [1004, "worktree_ready", "pr_opened", "PR_OPENED"],
      [1004 + TRAVEL, "pr_opened", "worktree_ready", "FIX"],
    ]);
  });

  it("reads a task's trail once while the task stays the same object, and again when a delta replaces it", () => {
    const m = new Moves();
    const S = merge(snap(1000, [], [placed("PROJ-1", [["worktree_ready", "WORKTREE_READY", 900]])]));
    const agent = S.flows["in-progress"].agents[0];
    const trail = agent.trail;
    let reads = 0;
    Object.defineProperty(agent, "trail", { get: () => (reads++, trail) });

    m.observe(S, 1000);
    m.observe({ ...S }, 1001);
    expect(reads).toBe(1); // the page load reads it, the same object never again

    const next = { ...agent, trail: [...trail!, { state: "pr_opened", event: "PR_OPENED", at: 1002 }] };
    m.observe(
      { ...S, now: 1004, flows: { ...S.flows, "in-progress": { ...S.flows["in-progress"], agents: [next] } } },
      1004,
    );
    expect(m.events.map((e) => e.to)).toEqual(["pr_opened"]);
  });

  it("passes over the steps a replaced row already had without building their ids", () => {
    const m = new Moves();
    m.observe(merge(snap(30_000, [], [placed("PROJ-1", [["worktree_ready", "WORKTREE_READY", 100]])])), 30_000);
    const S = merge(
      snap(
        30_000,
        [],
        [
          placed("PROJ-1", [
            ["worktree_ready", "WORKTREE_READY", 100],
            ["pr_opened", "PR_OPENED", 30_001],
          ]),
        ],
      ),
    );
    const [old, recent] = S.flows["in-progress"].agents[0].trail!;
    let reads = 0;
    Object.defineProperty(old, "event", { get: () => (reads++, "WORKTREE_READY") });
    Object.defineProperty(recent, "event", { value: "PR_OPENED" });

    m.observe(S, 30_002);

    expect(reads).toBe(0);
    expect(m.events.map((e) => e.to)).toEqual(["pr_opened"]);
  });

  it("turns a task's Board state change between snapshots into the transition's event", () => {
    const m = new Moves();
    m.observe(merge(snap(1000, [task("PROJ-1", "ready")], [])), 1000);

    m.observe(merge(snap(1004, [task("PROJ-1", "in_progress"), task("PROJ-2", "ready")], [])), 1004);

    expect(m.events.map((e) => [e.machine, e.task, e.at, e.from, e.to, e.event])).toEqual([
      ["board", "PROJ-1", 1004, "ready", "in_progress", "CLAIM"],
      ["board", "PROJ-2", 1004, null, "ready", "CREATE"],
    ]);
  });

  it("flares a DAG whose run ended since the last poll at the time it is seen", () => {
    const m = new Moves();
    m.observe(merge(snap(1000, [], [])), 1000);
    expect(m.flare["board-scheduler"]).toBe(Date.parse("2026-09-30T20:00:00Z") / 1000);

    m.observe(merge(snap(1004, [], [], "2026-09-30T21:00:00Z")), 1004);

    expect(m.flare["board-scheduler"]).toBe(1004);
  });

  it("after a resync, plays nothing that changed while the page was away", () => {
    const m = new Moves();
    m.observe(
      merge(snap(1000, [task("PROJ-1", "ready")], [placed("PROJ-1", [["worktree_ready", "WORKTREE_READY", 900]])])),
      1000,
    );

    m.resync();
    m.observe(
      merge(
        snap(
          3000,
          [task("PROJ-1", "in_progress")],
          [
            placed("PROJ-1", [
              ["worktree_ready", "WORKTREE_READY", 900],
              ["pr_opened", "PR_OPENED", 2000],
              ["worktree_ready", "FIX", 2100],
            ]),
          ],
          "2026-09-30T21:00:00Z",
        ),
      ),
      3000,
    );

    expect(m.events).toEqual([]);
    expect(m.flare["board-scheduler"]).toBe(Date.parse("2026-09-30T21:00:00Z") / 1000);
  });

  it("after a resync, keeps no Board move from before it, so no task is drawn in a state it has since left", () => {
    const m = new Moves();
    m.observe(merge(snap(1000, [task("PROJ-1", "ready")], [])), 1000);
    m.observe(merge(snap(1004, [task("PROJ-1", "in_progress")], [])), 1004);

    m.resync();
    m.observe(merge(snap(3000, [task("PROJ-1", "review")], [])), 3000);

    expect(m.events.filter((e) => e.machine === "board")).toEqual([]);
  });

  it("queues a task's moves at most one travel ahead, so a burst nobody watched cannot bank a replay", () => {
    const m = new Moves();
    m.observe(merge(snap(1000, [], [placed("PROJ-1", [["worktree_ready", "WORKTREE_READY", 900]])])), 1000);

    for (let i = 1; i <= 20; i++)
      m.observe(
        merge(
          snap(
            1000,
            [],
            [
              placed(
                "PROJ-1",
                Array.from(
                  { length: i + 1 },
                  (_, k) => ["worktree_ready", `STEP${k}`, 900 + k * 101] as [string, string, number],
                ),
              ),
            ],
          ),
        ),
        1000 + i,
      );

    expect(Math.max(...m.events.map((e) => e.at))).toBeLessThanOrEqual(1020 + TRAVEL);
  });

  it("after a resync, plays nothing it had queued ahead and starts each task's queue afresh", () => {
    const m = new Moves();
    m.observe(
      merge(snap(1000, [task("PROJ-1", "ready")], [placed("PROJ-1", [["worktree_ready", "WORKTREE_READY", 900]])])),
      1000,
    );
    m.observe(
      merge(
        snap(
          1000,
          [task("PROJ-1", "ready")],
          [
            placed("PROJ-1", [
              ["worktree_ready", "WORKTREE_READY", 900],
              ["pr_opened", "PR_OPENED", 1001],
              ["worktree_ready", "FIX", 1002],
            ]),
          ],
        ),
      ),
      1002,
    );

    m.resync();
    m.observe(
      merge(
        snap(
          1003,
          [task("PROJ-1", "ready")],
          [
            placed("PROJ-1", [
              ["worktree_ready", "WORKTREE_READY", 900],
              ["pr_opened", "PR_OPENED", 1001],
              ["worktree_ready", "FIX", 1002],
              ["pr_opened", "PR_OPENED", 1003],
            ]),
          ],
        ),
      ),
      1003,
    );

    expect(m.events).toEqual([]);
  });

  it("after a resync, plays the next step when the stream delivers it, though a delta leaves the snapshot's clock behind", () => {
    const m = new Moves();
    m.observe(merge(snap(1000, [], [placed("PROJ-1", [["worktree_ready", "WORKTREE_READY", 900]])])), 1000);

    m.resync();
    m.observe(
      merge(
        snap(
          1000,
          [],
          [
            placed("PROJ-1", [
              ["worktree_ready", "WORKTREE_READY", 900],
              ["pr_opened", "PR_OPENED", 1050],
            ]),
          ],
        ),
      ),
      1060,
    );
    m.observe(
      merge(
        snap(
          1000,
          [],
          [
            placed("PROJ-1", [
              ["worktree_ready", "WORKTREE_READY", 900],
              ["pr_opened", "PR_OPENED", 1050],
              ["worktree_ready", "FIX", 1070],
            ]),
          ],
        ),
      ),
      1080,
    );

    expect(m.events.map((e) => [e.event, e.at])).toEqual([["FIX", 1080]]);
  });

  it("forgets moves older than an hour", () => {
    const m = new Moves();
    m.observe(merge(snap(10000, [], [placed("PROJ-1", [["worktree_ready", "WORKTREE_READY", 5000]])])), 10000);
    m.observe(
      merge(
        snap(
          10000,
          [],
          [
            placed("PROJ-1", [
              ["worktree_ready", "WORKTREE_READY", 5000],
              ["pr_opened", "PR_OPENED", 10001],
            ]),
          ],
        ),
      ),
      10001,
    );
    expect(m.events.map((e) => e.at)).toEqual([10001]);

    m.observe(merge(snap(10000 + HOUR + 2, [], [])), 10001 + HOUR + 1);

    expect(m.events).toEqual([]);
  });
});

describe("a page opened while the server is still reading its board", () => {
  it("places the Board the server finished reading at once instead of moving every task onto it", () => {
    const m = new Moves();
    m.observe(
      merge({ ...snap(1000, [], [placed("PROJ-1", [["worktree_ready", "START", 900]])]), reading: true }),
      1000,
    );

    m.observe(
      merge(
        snap(
          1010,
          [task("PROJ-1", "in_progress"), task("PROJ-2", "review")],
          [
            placed("PROJ-1", [
              ["worktree_ready", "START", 900],
              ["pr_opened", "PR_OPENED", 1005],
            ]),
          ],
        ),
      ),
      1010,
    );

    expect(m.events).toEqual([]);
  });
});

describe("a Done task on the Star Map under its keep", () => {
  const NOON = Date.UTC(2026, 10, 26, 19, 0) / 1000; // 12:00 America/Denver
  const sky = (keeps: BoardKeeps, now = NOON) =>
    ({
      now,
      keeps,
      board: { machine: { states: [{ id: "done", final: true }, { id: "doing" }] }, agents: [] },
    }) as never;
  const aged = (state: string, ago: number) => ({ id: "T", title: "", model: "", state, entered: NOON - ago }) as never;

  it("stays for the Star Map's hours and goes after them, whatever the Kanban keeps", () => {
    const keeps: BoardKeeps = {
      starmap: { keep: "hours", hours: 6 },
      kanban: { keep: "hours", hours: 720 },
      timezone: "UTC",
    };
    expect(stale(sky(keeps), aged("done", 5 * 3600))).toBe(false);
    expect(stale(sky(keeps), aged("done", 7 * 3600))).toBe(true);
  });

  it.each([
    ["America/Denver", Date.UTC(2026, 10, 27, 7, 0) / 1000],
    ["Europe/Berlin", Date.UTC(2026, 10, 26, 23, 0) / 1000],
  ])("goes at %s's own midnight, and never for an open task", (timezone, midnight) => {
    const keeps: BoardKeeps = { starmap: { keep: "midnight", hours: 24 }, kanban: KEEP_DEFAULT, timezone };
    expect(stale(sky(keeps, midnight - 1), aged("done", 3600))).toBe(false);
    expect(stale(sky(keeps, midnight), aged("done", 3600))).toBe(true);
    expect(stale(sky(keeps, NOON + 1000 * 3600), aged("doing", 900 * 3600))).toBe(false);
  });
});
