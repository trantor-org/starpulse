import { describe, expect, it } from "vitest";
import {
  LABEL_MAX,
  bigPlace,
  captions,
  chartHeight,
  dagData,
  filterRows,
  panesOf,
  place,
  places,
  runner,
  stepLabels,
  ties,
  runTook,
  type DagData,
} from "./dagsModel";
import { jobsData } from "../../tests/jobsFixtures";
import type { Dag, DagStep, JobRun, Machine, RunStatus } from "../../api";

const step = (name: string, depends: string[] = [], status: RunStatus = "SUCCEEDED"): DagStep => ({
  name,
  depends,
  status,
  kind: null,
  precondition: null,
  lock: null,
  last: [],
});
const dag = (name: string, status: RunStatus, over: Partial<Dag> = {}): Dag => ({
  id: "row",
  name,
  status,
  runId: "",
  startedOn: "",
  finishedOn: "",
  schedule: [],
  rerun: null,
  startUrl: "",
  steps: [step("a"), step("b", ["a"])],
  ...over,
});

const board: Machine = {
  states: [
    { id: "ready", name: "Ready", initial: false, final: false },
    { id: "review", name: "Review", initial: false, final: false },
  ],
  transitions: [{ source: "ready", target: "review", event: "pr_opened" }],
  writers: { pr_opened: [{ actor: "runs/pr-watch", trigger: "schedule" }] },
  launches: { "runs/triage": { skill: "triaging", machine: "triage-flow" } },
  dagActors: ["runs/reaper"],
};

const data: DagData = jobsData({
  now: 1000,
  dags: [
    dag("runs/pr-watch", "SUCCEEDED", { finishedOn: "1970-01-01T00:10:00Z", startedOn: "1970-01-01T00:09:00Z" }),
    dag("runs/triage", "FAILED", {
      steps: [step("scan"), step("fix", ["scan"], "FAILED")],
      finishedOn: "1970-01-01T00:12:00Z",
    }),
    dag("runs/reaper", "NOT_STARTED"),
    dag("runs/backup", "QUEUED"),
    dag("runs/deploy", "SUCCEEDED", {
      finishedOn: "1970-01-01T00:11:00Z",
      active: [
        {
          id: "row",
          runId: "r1",
          status: "RUNNING",
          startedOn: "1970-01-01T00:15:00Z",
          step: "b",
          stepStartedOn: "",
          steps: { a: "SUCCEEDED", b: "RUNNING" },
        },
      ],
    }),
    dag("runs/lost", "ABORTED"),
    dag("runs/stray", "SUCCEEDED"),
  ],
  domains: [
    { name: "Board", dags: [{ name: "runs/pr-watch" }, { name: "runs/triage" }, { name: "runs/reaper" }] },
    { name: "Ops", dags: [{ name: "runs/backup" }, { name: "runs/deploy" }, { name: "runs/lost" }] },
  ],
  cues: [{ dag: "runs/reaper", event: "task_ready", state: "ready", on: "a push to main" }],
  flows: [{ name: "board", machine: board }],
  // the group of a row is the adapter instance that lists it
  rows: {
    "runs/triage": { group: "github" },
    "runs/pr-watch": { group: "github" },
    "runs/reaper": { group: "temporal" },
    "runs/lost": { group: "woodpecker" },
    "runs/stray": { group: "woodpecker" },
    "runs/deploy": { group: "woodpecker" },
    "runs/backup": { group: "woodpecker" },
  },
  panes: {
    processing: ["runs/deploy", "runs/backup"],
    idle: ["runs/triage", "runs/pr-watch", "runs/reaper", "runs/lost", "runs/stray"],
  },
});

describe("a DAG's Board ties", () => {
  it("reads the event that cues it, the transition it writes and the skill it launches", () => {
    expect(ties(data, "runs/reaper")[0]).toMatchObject({ kind: "cue", ev: "task_ready", text: "on task_ready" });
    expect(ties(data, "runs/pr-watch")).toEqual([
      expect.objectContaining({ kind: "writes", ev: "pr_opened", text: "Review", note: "pr_opened: Ready → Review" }),
    ]);
    expect(ties(data, "runs/triage")).toEqual([
      expect.objectContaining({
        kind: "launches",
        text: "triaging",
        note: "launches triaging",
      }),
    ]);
  });

  it("names the machine a launched skill runs only when the page draws that machine", () => {
    const flows = [
      ...data.flows,
      { name: "triage-flow", machine: { states: [], transitions: [] } as unknown as Machine },
    ];
    expect(ties({ ...data, flows }, "runs/triage")).toEqual([
      expect.objectContaining({ note: "launches triaging, which runs the triage-flow machine" }),
    ]);
  });

  it("names a Board actor that writes no transition, and none for a DAG that touches the Board nowhere", () => {
    expect(ties({ ...data, model: { ...data.model, cues: [] } }, "runs/reaper")).toEqual([
      expect.objectContaining({ kind: "acts", text: "Board" }),
    ]);
    expect(ties(data, "runs/stray")).toEqual([]);
  });

  it("puts a tie that names a transition's event before one that does not", () => {
    const both = {
      ...data,
      model: {
        ...data.model,
        cues: [...data.model.cues, { dag: "runs/triage", event: "retry", state: "ready", on: "a failed run" }],
      },
    };

    expect(ties(both, "runs/triage").map((t) => t.kind)).toEqual(["cue", "launches"]);
  });
});

describe("filtering the catalog", () => {
  const all = data.model.rows;
  const names = (rs: typeof all) => rs.map((r) => r.name).sort();

  it("matches the search against a DAG's name, a step's name, its domain or its process", () => {
    expect(names(filterRows(all, { q: "pr-watch" }))).toEqual(["runs/pr-watch"]);
    expect(names(filterRows(all, { q: "FIX" }))).toEqual(["runs/triage"]);
    expect(names(filterRows(all, { q: "ops" }))).toEqual(["runs/backup", "runs/deploy", "runs/lost"]);
    expect(
      names(
        filterRows(
          all.map((r) => (r.name === "runs/triage" ? { ...r, process: "Triage" } : r)),
          { q: "triage" },
        ),
      ),
    ).toEqual(["runs/triage"]);
    expect(filterRows(all, { q: "  " })).toHaveLength(all.length);
  });

  it("narrows by Domain and the search together", () => {
    expect(names(filterRows(all, { dom: "Ops" }))).toEqual(["runs/backup", "runs/deploy", "runs/lost"]);
    expect(names(filterRows(all, { dom: "Board", q: "reaper" }))).toEqual(["runs/reaper"]);
  });
});

describe("the server's panes under a filter", () => {
  const names = (rs: { name: string }[]) => rs.map((r) => r.name);

  it("keep the server's order and drop the rows the filter leaves out", () => {
    const p = panesOf(data.model, filterRows(data.model.rows, { dom: "Ops" }));

    expect([names(p.processing), names(p.idle)]).toEqual([["runs/deploy", "runs/backup"], ["runs/lost"]]);
  });

  it("caption the first row of a group: its group where the group changes", () => {
    const p = panesOf(data.model, data.model.rows);

    expect(captions(p.idle)).toEqual(["github", null, "temporal", "woodpecker", null]);
    expect(captions(p.processing)).toEqual(["woodpecker", null]);
    expect(captions(panesOf(data.model, filterRows(data.model.rows, { q: "triage" })).idle)).toEqual(["github"]);
  });
});

describe("the panes' row grid", () => {
  const panes = () => panesOf(data.model, data.model.rows);

  it("puts the Processing row and the Idle row of one index at the same height, in the other column", () => {
    const p = panes(),
      { at } = places(p, false);
    p.processing.forEach((r, i) => expect(at.get(r.name)).toMatchObject({ col: 0, hs: 1, slot: i }));
    p.idle.forEach((r, i) => expect(at.get(r.name)).toMatchObject({ col: 1, hs: 1, slot: i }));
  });
  it("spends a caption band only on a slot where a row of either pane opens a group", () => {
    const p = panes(),
      { at, bands } = places(p, false);
    const open = (rs: typeof p.processing) => captions(rs).map((c) => c !== null);
    const [op, oi] = [open(p.processing), open(p.idle)];
    const slots = Math.max(p.processing.length, p.idle.length);
    const want = Array.from({ length: slots }, (_, i) => Boolean(op[i] || oi[i]));
    const rowAt = (i: number) => at.get((p.idle[i] ?? p.processing[i]).name)!;
    want.forEach((b, i) => expect(rowAt(i).band).toBe(b));
    want.forEach((_, i) => expect(rowAt(i).k).toBe(want.slice(0, i).filter(Boolean).length));
    expect(bands).toBe(want.filter(Boolean).length);
  });
  it("stacks Idle under Processing, and its header with it, at a phone's width", () => {
    const p = panes(),
      { at } = places(p, true);
    expect(at.get(p.idle[0].name)).toMatchObject({ col: 0, hs: 2, slot: p.processing.length });
    expect(at.get("idle-head")).toMatchObject({ col: 0, hs: 1, slot: p.processing.length });
  });
});

describe("a DAG's steps as a star map", () => {
  it("puts a step one column right of the deepest step it depends on, and fits the whole in the width", () => {
    const steps = [step("a"), step("b", ["a"]), step("c", ["a"]), step("d", ["b", "c"])];
    const p = place(steps, 220, 20, 7, 3, 5.5, 34, 7);

    expect(p.cols).toBe(3);
    expect(p.at.a.x).toBeLessThan(p.at.b.x);
    expect(p.at.b.x).toBe(p.at.c.x);
    expect(p.at.c.x).toBeLessThan(p.at.d.x);
    expect(p.at.b.y).not.toBe(p.at.c.y);
    expect(p.span).toBeLessThanOrEqual(220);
  });
});

describe("the modal's step chart", () => {
  const PX150 = 6.1 * 1.5;
  /** Every pair of names that sit on one line of the chart: a name's width is `PX150` a character, centred on its step. */
  const overprints = (steps: DagStep[], p: ReturnType<typeof place>) => {
    const h = p.tall;
    const line = (n: string) => Math.round(p.at[n].y + (p.up(n) ? -14 : 22));
    const half = (n: string) => (PX150 * n.length) / 2;
    const names = steps.map((s) => s.name);
    return names
      .flatMap((a, i) =>
        names
          .slice(i + 1)
          .filter((b) => line(a) === line(b) && Math.abs(p.at[a].x - p.at[b].x) < half(a) + half(b))
          .map((b) => `${a} / ${b}`),
      )
      .concat(names.filter((n) => line(n) < 0 || line(n) > h));
  };

  it("wraps a chart wider than its room onto rows below, every step inside the room and no two names overprinting", () => {
    const chain = Array.from({ length: 12 }, (_, i) => step(`stage-${i}`, i ? [`stage-${i - 1}`] : []));
    const p = bigPlace(chain, 0, chartHeight(1) - 12, PX150, 600);
    const bands = chain.map((s) => p.band?.[s.name]);

    expect(p.span).toBeLessThanOrEqual(600);
    expect(Math.max(...chain.map((s) => p.at[s.name].x))).toBeLessThan(600);
    expect(p.tops?.length ?? 0).toBeGreaterThan(1);
    expect(bands).toEqual([...bands].sort((a, b) => a - b));
    expect(p.tall).toBeGreaterThan(chartHeight(1) * ((p.tops?.length ?? 1) - 1));
    expect(chain.every((s) => p.at[s.name].y > (p.tops?.[p.band?.[s.name] ?? 0] ?? Infinity))).toBe(true);
    expect(overprints(chain, p)).toEqual([]);
  });

  it("keeps a chart that fits its room on one row", () => {
    const chain = Array.from({ length: 3 }, (_, i) => step(`stage-${i}`, i ? [`stage-${i - 1}`] : []));

    expect(bigPlace(chain, 0, chartHeight(1) - 12, PX150, 600).tops).toEqual([0]);
  });

  it("folds a fan wider than five into sub-columns of five, so a wide fan stays five steps high", () => {
    const fan = Array.from({ length: 12 }, (_, i) => step(`child-${i}`, ["root"]));
    const steps = [step("root"), ...fan];
    const p = bigPlace(steps, 0, chartHeight(5) - 12, PX150);
    const xs = new Set(fan.map((s) => p.at[s.name].x));

    expect(p.wide).toBe(5);
    expect(xs.size).toBe(3);
    expect(p.cols).toBe(2);
    expect(p.at.root.x).toBeLessThan(Math.min(...xs));
    expect(overprints(steps, p)).toEqual([]);
  });

  it("spaces adjacent single-step columns so their names at 150% text never overprint, alternating them above and below when they must share a line", () => {
    const chain = ["fetch", "scan", "classify-the-changes", "fix", "open-pull-request", "watch", "merge"];
    const steps = chain.map((n, i) => step(n, i ? [chain[i - 1]] : []));
    const tight = bigPlace(steps, 0, chartHeight(1) - 12, PX150),
      wide = bigPlace(steps, 1400, chartHeight(1) - 12, PX150);

    expect(tight.wide).toBe(1);
    expect(overprints(steps, tight)).toEqual([]);
    expect(overprints(steps, wide)).toEqual([]);
    expect(steps.some((s) => tight.up(s.name))).toBe(true);
    expect(wide.span).toBeLessThanOrEqual(1400);
    expect(tight.span).toBeLessThan(wide.span);
  });

  it("keeps names beside a stacked column clear of it", () => {
    const steps = [
      step("a"),
      step("left-branch", ["a"]),
      step("right-branch", ["a"]),
      step("join-them-up", ["left-branch", "right-branch"]),
      step("ship", ["join-them-up"]),
    ];
    const p = bigPlace(steps, 0, chartHeight(2) - 12, PX150);

    expect(overprints(steps, p)).toEqual([]);
  });

  /** A GitHub workflow as the adapter flattens it: each job a step, then each of its steps named `<job> / <step>` in a chain. */
  const workflow = (jobs: string[], each: string[]) =>
    jobs.flatMap((job) => [
      step(job),
      ...each.map((s, i) => step(`${job} / ${s}`, [i ? `${job} / ${each[i - 1]}` : job])),
    ]);
  const JOBS = [
    "Build the release directory",
    "Switch current to the release directory",
    "Apply merged changes through Temporal",
    "Page on two consecutive failed applies",
  ];
  const EACH = ["Set up job", "Run actions/checkout@v4", "Post Run actions/checkout@v4", "Complete job"];

  it("names a step by what follows its parent step's name, and cuts a long name to the label cap", () => {
    const long = "x".repeat(LABEL_MAX + 10);
    const labels = stepLabels([...workflow(JOBS.slice(0, 1), EACH), step("orphan / child"), step(long)]);

    expect(labels["Build the release directory"]).toBe("Build the release directory");
    expect(labels["Build the release directory / Set up job"]).toBe("Set up job");
    expect(labels["orphan / child"]).toBe("orphan / child");
    expect(labels[long]).toHaveLength(LABEL_MAX);
    expect(labels[long].endsWith("…")).toBe(true);
  });

  it("spaces a large workflow's columns by its steps' labels, not their full names", () => {
    const steps = workflow(JOBS, EACH);
    const p = bigPlace(steps, 0, chartHeight(4) - 12, PX150);

    // five columns: the jobs (39 characters at most) then four of labels (28 at most) need about 1500px; their full names (68) need about 3000
    expect(p.span).toBeLessThan(1600);
    expect(p.label["Apply merged changes through Temporal / Complete job"]).toBe("Complete job");
  });
});

describe("the runner a job runs on", () => {
  it("names the runner from the job's instance prefix", () => {
    expect([runner("temporal/nightly"), runner("woodpecker/push"), runner("github/ci"), runner("runs/x")]).toEqual([
      "Temporal",
      "Woodpecker",
      "GitHub",
      "Runs",
    ]);
  });
});

describe("the page's snapshot as the Jobs view reads it", () => {
  it("carries the sky's model of the jobs and each machine, and an empty model before the jobs are read", () => {
    const sky = {
      now: 5,
      jobs: data.model,
      flows: { board: { name: "board", machine: board, agents: [{ id: "T-1" }] } },
    } as unknown as Parameters<typeof dagData>[0];

    expect(dagData(sky)).toEqual({ now: 5, model: data.model, flows: [{ name: "board", machine: board }] });
    expect(dagData({ ...sky, jobs: null }).model.rows).toEqual([]);
  });
});

describe("how long a run took", () => {
  const run = (over: Partial<JobRun>): JobRun => ({
    id: "row",
    key: "1",
    status: "SUCCEEDED",
    line: "",
    url: "",
    live: false,
    startedOn: 100,
    endedOn: 280,
    ...over,
  });

  it("is its start to its end, or to now while it is live, and empty for a run with no start or end to read", () => {
    expect(runTook(run({}), 9999)).toBe("3m 0s");
    expect(runTook(run({ live: true, endedOn: null }), 400)).toBe("5m 0s");
    expect(runTook(run({ startedOn: null }), 400)).toBe("");
    expect(runTook(run({ endedOn: null }), 400)).toBe("");
  });
});
