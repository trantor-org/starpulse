// The Clusters View model: one GET /api/views/clusters/model read, drawn as the server sent it.

import { apiFetch } from "./apiFetch";
import type { Post } from "./subscribe";
import type { ClustersViewModel } from ".";

export const CLUSTERS_MODEL_URL = "/api/views/clusters/model";

/** How long the read may take, its body included, before it rejects. */
const READ_TIMEOUT_MS = 30_000;

/** The Clusters View model; null when the server refuses the read. */
export async function readClusters(get: Post = apiFetch): Promise<ClustersViewModel | null> {
  const resp = await get(CLUSTERS_MODEL_URL, { signal: AbortSignal.timeout(READ_TIMEOUT_MS) });
  return resp.ok ? ((await resp.json()) as ClustersViewModel) : null;
}
