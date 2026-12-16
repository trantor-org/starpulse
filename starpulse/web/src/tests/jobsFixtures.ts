// A page test's stand-in for the server's `list` view query: the Jobs View model of raw jobs, each row holding the little a test reads of a job
// (its phase, domain, group, steps, times and facts) and whatever the test names for the rest. The server's own derivation is tested in Python.
import type { Cue, Dag, Domain, JobRow, JobsModel, Pool } from "../api";
import type { DagData } from "../features/dags/dagsModel";

/** The jobs a test draws and what rides beside them; `rows` overrides fields of the row of a job by its name, and `panes` the server's order. */
export interface JobsSpec {
  now: number;
  dags: Dag[];
  domains?: Domain[];
  pools?: Pool[];
  cues?: Cue[];
  flows?: DagData["flows"];
  rows?: Record<string, Partial<JobRow>>;
  panes?: JobsModel["panes"];
  runHours?: JobsModel["runHours"];
}

const epoch = (stamp: string) => (stamp ? Date.parse(stamp) / 1000 : 0);

/** A job's row, its `over` fields laid over what its raw job says. */
function rowOf(job: Dag, homes: Map<string, { domain: string; process: string | null }>, over: Partial<JobRow> = {}): JobRow {
  const run = job.active?.[0], home = homes.get(job.name);
  const phase: JobRow["phase"] = run || job.status === "running" ? "running" : job.status === "queued" ? "queued" : job.status === "failed" || job.status === "aborted" ? "failed" : job.status === "not_started" ? "idle" : "ok";
  const stats = job.stats;
  return {
    name: job.name, domain: home?.domain ?? "Other", process: home?.process ?? null, phase, group: job.name.split("/")[0], note: "",
    steps: Object.fromEntries(job.steps.map((s) => [s.name, run?.steps[s.name] ?? s.status])),
    startedAt: epoch(run?.startedAt ?? job.startedAt), finishedAt: epoch(job.finishedAt), step: run?.step ?? "",
    facts: { schedule: job.schedule.join(", ") || "manual", runs: stats?.runs ?? null, hours: stats?.hours ?? null, medianSeconds: stats?.medianSeconds ?? null, p95Seconds: stats?.p95Seconds ?? null, failureShare: stats?.failureShare ?? null, rerun: job.rerun },
    runs: [], job, ...over,
  };
}

/** The page's Jobs data for `spec`: Processing holds the jobs with a run in flight and Idle every other, each in the order given unless `panes` says otherwise. */
export function jobsData({ now, dags, domains = [], pools = [], cues = [], flows = [], rows: over = {}, panes, runHours = [] }: JobsSpec): DagData {
  const homes = new Map(domains.flatMap((d) => d.dags.map((x) => [x.name, { domain: d.name, process: d.processes?.find((p) => p.dags.some((y) => y.name === x.name))?.name ?? null }] as const)));
  const rows = dags.map((d) => rowOf(d, homes, over[d.name]));
  const live = (r: JobRow) => r.phase === "running" || r.phase === "queued";
  const names = (keep: (r: JobRow) => boolean) => rows.filter(keep).map((r) => r.name);
  const counts = new Map<string, number>();
  for (const r of rows) counts.set(r.domain, (counts.get(r.domain) ?? 0) + 1);
  const model: JobsModel = {
    rows, panes: panes ?? { processing: names(live), idle: names((r) => !live(r)) }, domainCounts: [...counts].map(([domain, count]) => ({ domain, count })),
    runHours, domains, cues, pools, error: null,
  };
  return { model, flows, now };
}
