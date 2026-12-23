// The Clusters view's read: every page of GET /api/tasks, the Board's list.

import { apiFetch } from "./apiFetch";
import type { Post } from "./subscribe";
import type { TaskSummary, TaskSummaryPage } from ".";

/** The largest page the list answers. */
export const CLUSTERS_TASKS_URL = "/api/tasks?limit=250";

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

/** The listed tasks and the stream position of the first page, from which a follow misses no change; null when the server refuses a page. */
export async function readTasks(get: Post = apiFetch): Promise<{ position: number; items: TaskSummary[] } | null> {
  const signal = AbortSignal.timeout(READ_TIMEOUT_MS),
    items: TaskSummary[] = [];
  let position: number | undefined,
    cursor = "";
  const ahead = takeEarlyList();
  do {
    const url = cursor ? `${CLUSTERS_TASKS_URL}&cursor=${encodeURIComponent(cursor)}` : CLUSTERS_TASKS_URL;
    const early = await ahead[url]?.catch(() => undefined);
    const resp = early?.ok ? early : await get(url, { signal });
    if (!resp.ok) return null;
    const page = (await resp.json()) as TaskSummaryPage;
    position ??= page.position;
    items.push(...page.items);
    cursor = page.next ?? "";
  } while (cursor);
  return { position, items };
}
