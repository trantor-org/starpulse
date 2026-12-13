// The jobs the Jobs page lists: one GET /api/jobs read, then the jobs subscription on POST /graphql from the position it returned.

import { apiFetch } from "./apiFetch";
import { follow, type Ended, type Post } from "./subscribe";
import type { Dag, Jobs } from ".";

const RUN = "runId url status raw startedAt steps task pr commit attempt failure";
const JOB_FIELDS = [
  "name status raw runId startUrl startedAt finishedAt schedule pool",
  "steps { name depends status raw kind precondition lock last }",
  "stats { runs hours medianSeconds p95Seconds failureShare }",
  "rerun { key repeats step }",
  `active { ${RUN} step stepStartedAt }`,
  `failed { ${RUN} finishedAt params }`,
  `closed { ${RUN} finishedAt params }`,
].join(" ");
const DOMAINS = "domains { name dags { name } processes { name dags { name } } } cues { dag event state on resolves grace } pools { name cap running queued }";
const SUBSCRIPTION = `subscription ($from: Int!) { jobs(from: $from) { jobs { ${JOB_FIELDS} } error ${DOMAINS} } }`;

/** How long the one read may take, its body included, before it rejects and the connection reads again. */
export const READ_TIMEOUT_MS = 30_000;

/** Every job on one page: a first page holding fewer than its `total` is asked again for that many. `ahead` is a first page already asked for. */
export async function readJobs(get: Post = apiFetch, ahead?: Promise<Pick<Response, "ok" | "json">>): Promise<Jobs | null> {
  const read = async (query: string, asked?: Promise<Pick<Response, "ok" | "json">>) => {
    const resp = await (asked ?? get(`/api/jobs${query}`, { signal: AbortSignal.timeout(READ_TIMEOUT_MS) }));
    return resp.ok ? ((await resp.json()) as Jobs) : null;
  };
  // the first page may be the one index.html's head already asked for: it fails like any read, and the retry asks for itself
  const first = await read("", ahead);
  return first && first.total > first.items.length ? read(`?limit=${first.total}`) : first;
}

/** What a change hands over beside the job list: the domains, the cues and the pools, whole. */
export type JobsBeside = Pick<Jobs, "domains" | "cues" | "pools">;

/** Each change after `from` hands over the full job list, the runs error and what rides beside them; `end` says why the stream stopped, unless `close` stopped it. */
export function followJobs(
  from: number,
  on: { jobs(list: Dag[], error: string | null, beside: JobsBeside): void; end(why: Ended): void },
  post: Post = apiFetch,
): { close(): void } {
  return follow<{ jobs: Dag[]; error: string | null } & JobsBeside>(SUBSCRIPTION, "jobs", from, { change: (c) => on.jobs(c.jobs, c.error, c), end: on.end }, post);
}
