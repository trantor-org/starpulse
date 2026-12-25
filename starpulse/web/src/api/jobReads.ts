// The jobs the Jobs page lists: the pages of GET /api/v1/jobs, the rows of its jobs and the panes built here, then the event stream of GET /api/v1/jobs from the position the first page returned,
// and the one-job read of the job the page opens.

import { apiFetch } from "./apiFetch";
import { followEvents, type Ended, type Post } from "./subscribe";
import type { Domain, JobBody, JobItem, JobRow, JobsChange, JobsModel, JobsV1, TiedJob } from ".";

/** The first page of the jobs, the largest the server answers; each next one is asked by the token the one before names. */
export const JOBS_URL = "/api/v1/jobs?pageSize=250";

/** How long the one read may take, its body included, before it rejects and the connection reads again. */
export const READ_TIMEOUT_MS = 30_000;

/** The Jobs model with the stream position it was read at, and the tied jobs it does not list. */
export interface JobsRead {
  position: number;
  model: JobsModel;
  tied: TiedJob[];
}

/** The epoch seconds of an ISO 8601 `stamp` (UTC when it names no offset); 0 for an empty or unreadable one. */
function epoch(stamp: string): number {
  return Date.parse(/(Z|[+-]\d\d(:?\d\d)?)$/.test(stamp) ? stamp : `${stamp}Z`) / 1000 || 0;
}

/** Each job's domain and the process package of its domain it belongs to (`Other` when the domain packages processes but omits it, null when it has none). */
function homesOf(domains: Domain[]): Map<string, [string, string | null]> {
  const homes = new Map<string, [string, string | null]>();
  for (const d of domains) {
    const processes = d.processes ?? [];
    for (const p of processes) for (const j of p.dags) homes.set(j.name, [d.name, p.name]);
    for (const j of d.dags)
      if (!processes.length || !homes.has(j.name)) homes.set(j.name, [d.name, processes.length ? "Other" : null]);
  }
  return homes;
}

/** A job as its row: what the page draws of it. */
function rowOf(job: JobItem, homes: Map<string, [string, string | null]>): JobRow {
  const [domain, process] = homes.get(job.name) ?? ["Other", null];
  return {
    name: job.name,
    domain,
    process,
    group: job.name.split("/")[0],
    phase: job.phase,
    note: job.note,
    steps: job.stepStatus,
    startedOn: epoch(job.runStartedOn),
    finishedOn: epoch(job.finishedOn),
    step: job.step,
    facts: {
      schedule: job.schedule.join(", ") || "manual",
      runCount: job.runCount,
      failureShare: job.failureShare,
      rerun: job.rerun,
    },
    job,
  };
}

/** The Jobs read as the model the page holds: the rows of its jobs and what is derived from them, the rest as read. */
function jobsModel(read: JobsV1): JobsModel {
  const homes = homesOf(read.domains);
  const rows = (read.jobs as JobItem[]).map((job) => rowOf(job, homes));
  return { rows, ...jobsDerived(rows), domains: read.domains, cues: read.cues, pools: read.pools, error: read.error };
}

/** Every job with its stream position; null when the server refuses the read. `ahead` is a read already asked for, as index.html's head may have. */
export async function readJobs(
  get: Post = apiFetch,
  ahead?: Promise<Pick<Response, "ok" | "json">>,
): Promise<JobsRead | null> {
  const ask = (url: string) => get(url, { signal: AbortSignal.timeout(READ_TIMEOUT_MS) });
  let resp = await (ahead ?? ask(JOBS_URL));
  if (!resp.ok) return null;
  const read = (await resp.json()) as JobsV1;
  const jobs = [...read.jobs];
  for (let token = read.nextPageToken; token;) {
    resp = await ask(`${JOBS_URL}&pageToken=${encodeURIComponent(token)}`);
    if (!resp.ok) return null;
    const page = (await resp.json()) as JobsV1;
    jobs.push(...page.jobs);
    token = page.nextPageToken;
  }
  return { position: read.position, model: jobsModel({ ...read, jobs }), tied: read.tied };
}

/** The one job `name` with its runs and p95 duration; null when the server refuses the read. */
export async function readJob(name: string, get: Post = apiFetch): Promise<JobBody | null> {
  const resp = await get(`/api/v1/jobs/${name.split("/").map(encodeURIComponent).join("/")}`, {
    signal: AbortSignal.timeout(READ_TIMEOUT_MS),
  });
  return resp.ok ? ((await resp.json()) as JobBody) : null;
}

/** Each change after `from` hands over the rows of the jobs it changed (`applyJobsChange` folds them into the model held); `end` says why the stream stopped, unless `close` stopped it. */
export function followJobs(
  from: number,
  on: { jobs(change: JobsChange): void; end(why: Ended): void },
  post: Post = apiFetch,
): { close(): void } {
  return followEvents<JobsChange>(`/api/v1/jobs?from=${from}`, { change: on.jobs, end: on.end }, post);
}

type Derived = Pick<JobsModel, "panes" | "domainCounts">;

/** Whether `a` sorts before `b` field by field, as the server's tuples order (`list_jobs`). */
function order(a: (string | number | boolean)[], b: (string | number | boolean)[]): number {
  for (const [i, x] of a.entries()) if (x !== b[i]) return x < b[i] ? -1 : 1;
  return 0;
}
const byName = (r: JobRow) => [r.group, r.name.toLowerCase(), r.name];
const byStart = (r: JobRow) => [r.group, r.phase === "queued", r.startedOn, r.name.toLowerCase(), r.name];

/** What is derived from every row: the panes, ordered by group then name (Processing's by when its run began, a queued job last), and the jobs per Domain in the order each first shows. */
export function jobsDerived(rows: JobRow[]): Derived {
  const live = (r: JobRow) => r.phase === "running" || r.phase === "queued";
  const names = (kept: JobRow[], key: (r: JobRow) => (string | number | boolean)[]) =>
    kept.toSorted((a, b) => order(key(a), key(b))).map((r) => r.name);
  const counts = new Map<string, number>();
  for (const r of rows) counts.set(r.domain, (counts.get(r.domain) ?? 0) + 1);
  return {
    panes: {
      processing: names(rows.filter(live), byStart),
      idle: names(
        rows.filter((r) => !live(r)),
        byName,
      ),
    },
    domainCounts: [...counts].map(([domain, count]) => ({ domain, count })),
  };
}

/** `model` with the rows of `change` in it, each replacing the row of its name or joining last, the pools and the error as the change says, and what is derived from every row drawn again. */
export function applyJobsChange(model: JobsModel, change: JobsChange): JobsModel {
  const changed = new Map(change.rows.map((r) => [r.name, r]));
  const held = new Set(model.rows.map((r) => r.name));
  const rows = [...model.rows.map((r) => changed.get(r.name) ?? r), ...change.rows.filter((r) => !held.has(r.name))];
  return { ...model, rows, ...jobsDerived(rows), pools: change.pools, error: change.error };
}
