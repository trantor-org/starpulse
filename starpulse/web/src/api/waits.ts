// What a task waits on, read from its relations, for a screen that holds no links for it.
import { apiFetch } from "./apiFetch";
import { dependencyOf } from "./pageStream";
import { listedRelations, type Ask } from "./v1";

const WAITS_TIMEOUT_MS = 15_000;

/** What task `id` waits on, as a card holds it, from its relations; null when they could not be read. */
export async function fetchWaits(id: string, fetcher: typeof apiFetch = apiFetch): Promise<string[] | null> {
  const ask: Ask = async <T>(url: string) => {
    const response = await fetcher(url, { signal: AbortSignal.timeout(WAITS_TIMEOUT_MS) });
    return response.ok ? ((await response.json()) as T) : undefined;
  };
  try {
    const { items } = await listedRelations(ask, `taskId=${JSON.stringify(id)}`);
    return items
      .filter((r) => r.type === "WAITS_ON")
      .map((r) => dependencyOf({ kind: "TASK", task: { key: r.relatedTaskKey }, criterion: r.criterion }));
  } catch {
    return null;
  }
}
