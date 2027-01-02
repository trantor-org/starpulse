// A page test's stand-in for the jobs reads: the Jobs model of raw jobs, each row holding the little a test reads of a job
// (its phase, domain, group, steps, times and facts) and whatever the test names for the rest. The server's own derivation is tested in Python.
import type { Cue, Dag, Domain, JobBody, JobRow, JobsModel, Pool } from "../api";
import type { DagData } from "../features/dags/dagsModel";
import { spelled } from "./spelled";

/** The jobs a test draws and what rides beside them; `rows` overrides fields of the row of a job by its name, `detail` those of its one-job read, and `panes` the server's order. */
export interface JobsSpec {
  now: number;
  dags: Dag[];
  domains?: Domain[];
  pools?: Pool[];
  cues?: Cue[];
  flows?: DagData["flows"];
  rows?: Record<string, Partial<JobRow>>;
  detail?: Record<string, Partial<JobBody>>;
  panes?: JobsModel["panes"];
}

const epoch = (stamp: string) => (stamp ? Date.parse(stamp) / 1000 : 0);

/** A job's row, its `over` fields laid over what its raw job says. */
function rowOf(
  job: Dag,
  homes: Map<string, { domain: string; process: string | null }>,
  over: Partial<JobRow> = {},
): JobRow {
  const run = job.active?.[0],
    home = homes.get(job.name);
  const phase: JobRow["phase"] =
    run || job.status === "RUNNING"
      ? "RUNNING"
      : job.status === "QUEUED"
        ? "QUEUED"
        : job.status === "FAILED" || job.status === "ABORTED"
          ? "FAILED"
          : job.status === "NOT_STARTED"
            ? "IDLE"
            : "OK";
  const row = {
    id: job.id,
    name: job.name,
    domain: home?.domain ?? "Other",
    process: home?.process ?? null,
    phase,
    group: job.name.split("/")[0],
    note: "",
    steps: Object.fromEntries(job.steps.map((s) => [s.name, run?.steps[s.name] ?? s.status])),
    startedOn: epoch(run?.startedOn ?? job.startedOn),
    finishedOn: epoch(job.finishedOn),
    step: run?.step ?? "",
    facts: { schedule: job.schedule.join(", ") || "manual", runCount: 0, failureShare: null, rerun: job.rerun },
    ...over,
  };
  const { active: _active, failed: _failed, closed: _closed, ...listed } = job;
  const item = {
    ...listed,
    phase: row.phase,
    note: row.note,
    stepStatus: row.steps,
    step: row.step,
    runStartedOn: run?.startedOn ?? job.startedOn,
    runCount: row.facts.runCount,
    failureShare: row.facts.failureShare,
  };
  return { job: item, ...row };
}

/** The page's Jobs data for `spec`: Processing holds the jobs with a run in flight and Idle every other, each in the order given unless `panes` says otherwise. */
export function jobsData({
  now,
  dags,
  domains = [],
  pools = [],
  cues = [],
  flows = [],
  rows: over = {},
  panes,
}: JobsSpec): DagData {
  const homes = new Map(
    domains.flatMap((d) =>
      d.dags.map(
        (x) =>
          [
            x.name,
            { domain: d.name, process: d.processes?.find((p) => p.dags.some((y) => y.name === x.name))?.name ?? null },
          ] as const,
      ),
    ),
  );
  const rows = dags.map((d) => rowOf(d, homes, over[d.name]));
  const live = (r: JobRow) => r.phase === "RUNNING" || r.phase === "QUEUED";
  const names = (keep: (r: JobRow) => boolean) => rows.filter(keep).map((r) => r.name);
  const counts = new Map<string, number>();
  for (const r of rows) counts.set(r.domain, (counts.get(r.domain) ?? 0) + 1);
  const model: JobsModel = {
    rows,
    panes: panes ?? { processing: names(live), idle: names((r) => !live(r)) },
    domainCounts: [...counts].map(([domain, count]) => ({ domain, count })),
    domains,
    cues,
    pools,
    error: null,
  };
  return spelled({ model, flows, now });
}

/** The body the server answers for the one job `name` of `spec`: its list item, its runs and its p95 duration. */
export function jobBody(spec: JobsSpec, name: string): JobBody {
  const job = spec.dags.find((d) => d.name === name)!,
    row = jobsData(spec).model.rows.find((r) => r.name === name)!;
  return spelled({
    ...row.job,
    active: job.active,
    failed: job.failed,
    closed: job.closed,
    runs: [],
    p95Seconds: null,
    ...spec.detail?.[name],
  });
}

/** A `fetch` answering each one-job read of `spec`. */
export const serveJobs = (spec: JobsSpec) => async (url: string) =>
  Response.json(spelled(jobBody(spec, url.replace("/api/v1/jobs/", ""))));
