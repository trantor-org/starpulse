// The Clusters view's read: every page of GET /api/tasks, the Board's list.

import { apiFetch } from "./apiFetch";
import type { Post } from "./subscribe";
import type { TaskSummary, TaskSummaryPage } from ".";

/** The largest page the list answers. */
export const CLUSTERS_TASKS_URL = "/api/tasks?limit=250";

/** How long the read may take, every page and body included, before it rejects. */
const READ_TIMEOUT_MS = 30_000;

/** The first page index.html's head asked for while the bundle loaded: the first read takes it once, and every later one asks for itself. */
function takeEarlyList(): Promise<Pick<Response, "ok" | "json">> | undefined {
  const head = globalThis as { __earlyList?: Promise<Pick<Response, "ok" | "json">> };
  const early = head.__earlyList;
  delete head.__earlyList;
  return early;
}

/** The listed tasks and the stream position of the first page, from which a follow misses no change; null when the server refuses a page. */
export async function readTasks(get: Post = apiFetch): Promise<{ position: number; items: TaskSummary[] } | null> {
  const signal = AbortSignal.timeout(READ_TIMEOUT_MS), items: TaskSummary[] = [];
  let position: number | undefined, cursor = "";
  let early = await takeEarlyList()?.catch(() => undefined);
  do {
    const resp = early?.ok ? early : await get(cursor ? `${CLUSTERS_TASKS_URL}&cursor=${encodeURIComponent(cursor)}` : CLUSTERS_TASKS_URL, { signal });
    early = undefined;
    if (!resp.ok) return null;
    const page = (await resp.json()) as TaskSummaryPage;
    position ??= page.position;
    items.push(...page.items);
    cursor = page.next ?? "";
  } while (cursor);
  return { position, items };
}
