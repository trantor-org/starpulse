// The jobs the Jobs page lists: the Jobs View model of one GET /api/views/jobs/model read, then the event stream of GET /api/jobs from the position it returned.

import { apiFetch } from "./apiFetch";
import { followEvents, type Ended, type Post } from "./subscribe";
import type { JobsModel, JobsViewModel } from ".";

export const JOBS_MODEL_URL = "/api/views/jobs/model";

/** How long the one read may take, its body included, before it rejects and the connection reads again. */
export const READ_TIMEOUT_MS = 30_000;

/** The Jobs View model with its stream position; null when the server refuses the read. `ahead` is a read already asked for, as index.html's head may have. */
export async function readJobs(get: Post = apiFetch, ahead?: Promise<Pick<Response, "ok" | "json">>): Promise<JobsViewModel | null> {
  const resp = await (ahead ?? get(JOBS_MODEL_URL, { signal: AbortSignal.timeout(READ_TIMEOUT_MS) }));
  return resp.ok ? ((await resp.json()) as JobsViewModel) : null;
}

/** Each change after `from` hands over the Jobs View model whole; `end` says why the stream stopped, unless `close` stopped it. */
export function followJobs(from: number, on: { jobs(model: JobsModel): void; end(why: Ended): void }, post: Post = apiFetch): { close(): void } {
  return followEvents<JobsModel>(`/api/jobs?from=${from}`, { change: on.jobs, end: on.end }, post);
}
