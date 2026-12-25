// The Clusters view's read: every page of GET /api/v1/tasks, the Board's list, and its milestones' keys.

import { apiFetch } from "./apiFetch";
import type { Post } from "./subscribe";
import type { TaskListedV1 } from ".";
import type { ClusterTask } from "../features/clusters/foldClusters";
import { PAGE_SIZE, UNFINISHED, listed, milestoneKeys, milestoneList, readMilestoneKeys, type Ask } from "./v1";

const FILTER = `filter=${encodeURIComponent(UNFINISHED)}`;

/** The largest page the list answers, of the Tasks the chart can draw. */
export const CLUSTERS_TASKS_URL = `/api/v1/tasks?pageSize=${PAGE_SIZE}&${FILTER}`;

/** The Tasks stream of that list from `position`: a Task that ends arrives as one that left it. */
export const clustersStreamUrl = (position: number) => `/api/v1/tasks?from=${position}&${FILTER}`;

/** How long the pages the read asks for itself may take, bodies included, before it rejects; a page index.html's head asked for has the head's limit. */
const READ_TIMEOUT_MS = 30_000;

type Early = Record<string, Promise<Pick<Response, "ok" | "json">>>;

/** The pages index.html's head asked for while the bundle loaded, by URL: the first read takes them once, and every later one asks for itself. */
function takeEarlyList(): Early {
  const head = globalThis as { __earlyList?: Early };
  const early = head.__earlyList ?? {};
  delete head.__earlyList;
  return early;
}

/** A listed task as the chart reads it, its milestone still the UUID v1 names it by. */
export const clusterTaskOf = ({ key, title, state, type, milestoneId, dependencies }: TaskListedV1): ClusterTask => ({
  id: key,
  title,
  state,
  type,
  milestone: milestoneId,
  dependencies: dependencies.map(({ kind, taskKey, done }) => ({
    kind,
    task: taskKey ? { id: taskKey } : null,
    done: !!done,
  })),
});

const askOf =
  (get: Post, signal: AbortSignal, ahead: Early = {}): Ask =>
  async <T>(url: string) => {
    const early = await ahead[url]?.catch(() => undefined);
    const resp = early?.ok ? early : await get(url, { signal });
    return resp.ok ? ((await resp.json()) as T) : undefined;
  };

/** Reads the keys of the milestones `ids` name that are not held yet; null when every one is. */
export const readKeys = (ids: (string | null)[], get: Post = apiFetch) =>
  readMilestoneKeys(askOf(get, AbortSignal.timeout(READ_TIMEOUT_MS)), ids);

/** The listed tasks and the stream position of the first page, from which a follow misses no change; throws when the server refuses a page. */
export async function readTasks(get: Post = apiFetch): Promise<{ position: number; items: TaskListedV1[] }> {
  const ask = askOf(get, AbortSignal.timeout(READ_TIMEOUT_MS), takeEarlyList());
  const keyed = milestoneList(ask);
  const read = await listed<TaskListedV1>(ask, CLUSTERS_TASKS_URL, "tasks");
  await milestoneKeys(ask, read.items, keyed);
  return read;
}
