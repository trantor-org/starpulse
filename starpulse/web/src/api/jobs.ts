// The jobs the Jobs page lists: the Jobs View model of one GET /api/views/jobs/model read, then the event stream of GET /api/jobs from the position it returned.

import { apiFetch } from "./apiFetch";
import { followEvents, type Ended, type Post } from "./subscribe";
import type { JobRow, JobsChange, JobsModel, JobsViewModel } from ".";

export const JOBS_MODEL_URL = "/api/views/jobs/model";

/** How long the one read may take, its body included, before it rejects and the connection reads again. */
export const READ_TIMEOUT_MS = 30_000;

/** The Jobs View model with its stream position; null when the server refuses the read. `ahead` is a read already asked for, as index.html's head may have. */
export async function readJobs(get: Post = apiFetch, ahead?: Promise<Pick<Response, "ok" | "json">>): Promise<JobsViewModel | null> {
  const resp = await (ahead ?? get(JOBS_MODEL_URL, { signal: AbortSignal.timeout(READ_TIMEOUT_MS) }));
  return resp.ok ? ((await resp.json()) as JobsViewModel) : null;
}

/** Each change after `from` hands over the rows of the jobs it changed (`applyJobsChange` folds them into the model held); `end` says why the stream stopped, unless `close` stopped it. */
export function followJobs(from: number, on: { jobs(change: JobsChange): void; end(why: Ended): void }, post: Post = apiFetch): { close(): void } {
  return followEvents<JobsChange>(`/api/jobs?from=${from}`, { change: on.jobs, end: on.end }, post);
}

type Derived = Pick<JobsModel, "panes" | "domainCounts" | "runHours">;

/** Whether `a` sorts before `b` field by field, as the server's tuples order (`list_jobs`). */
function order(a: (string | number | boolean)[], b: (string | number | boolean)[]): number {
  for (const [i, x] of a.entries()) if (x !== b[i]) return x < b[i] ? -1 : 1;
  return 0;
}
const byName = (r: JobRow) => [r.group, r.name.toLowerCase(), r.name];
const byStart = (r: JobRow) => [r.group, r.phase === "queued", r.startedAt, r.name.toLowerCase(), r.name];

/** What the server derives from every row (`list_jobs`): the panes, ordered by group then name (Processing's by when its run began, a queued job last), the jobs per Domain in the order each first shows, and the run hours, most first. */
export function jobsDerived(rows: JobRow[]): Derived {
  const live = (r: JobRow) => r.phase === "running" || r.phase === "queued";
  const names = (kept: JobRow[], key: (r: JobRow) => (string | number | boolean)[]) => kept.toSorted((a, b) => order(key(a), key(b))).map((r) => r.name);
  const counts = new Map<string, number>();
  for (const r of rows) counts.set(r.domain, (counts.get(r.domain) ?? 0) + 1);
  const spent = rows.flatMap((r) => (r.facts.hours ? [{ name: r.name, hours: r.facts.hours }] : []));
  return {
    panes: { processing: names(rows.filter(live), byStart), idle: names(rows.filter((r) => !live(r)), byName) },
    domainCounts: [...counts].map(([domain, count]) => ({ domain, count })),
    runHours: spent.toSorted((a, b) => b.hours - a.hours || (a.name < b.name ? -1 : a.name > b.name ? 1 : 0)),
  };
}

/** `model` with the rows of `change` in it, each replacing the row of its name or joining last, the pools and the error as the change says, and what is derived from every row drawn again. */
export function applyJobsChange(model: JobsModel, change: JobsChange): JobsModel {
  const changed = new Map(change.rows.map((r) => [r.name, r]));
  const held = new Set(model.rows.map((r) => r.name));
  const rows = [...model.rows.map((r) => changed.get(r.name) ?? r), ...change.rows.filter((r) => !held.has(r.name))];
  return { ...model, rows, ...jobsDerived(rows), pools: change.pools, error: change.error };
}
