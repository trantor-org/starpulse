// Archiving a task from the task view: what the confirm warns about, the one request, and the cards an archive removes.
import { apiFetch, PAGE_ACTOR } from "../../api/apiFetch";
import type { KanbanTask } from "./kanbanModel";
import type { Pull, Roles } from "../../api";

/** What the confirm warns of: the open pull request the task delivers, which archiving closes, and the agent session still working it. */
export interface ArchiveWarnings {
  pull: Pull | null;
  session: KanbanTask["live"];
}
export type ArchiveResult = { ok: true } | { ok: false; reason: string; skill: string };
export type ArchiveAction = "cancel" | "confirm";

export const archiveWarnings = (task: KanbanTask, roles: Roles): ArchiveWarnings => ({
  pull: task.prs.find((pr) => pr.delivered && !pr.merged && !pr.closed) ?? null,
  session: task.lane === roles.working ? task.live : null,
});

/** Archive one task by patching `archived: true`, recording `reason` as its comment when it is not empty; a refusal comes back as a value, never a throw. */
export async function postArchive(
  task: string,
  reason: string,
  fetcher: typeof apiFetch = apiFetch,
): Promise<ArchiveResult> {
  let response: Response;
  try {
    response = await fetcher(`/api/tasks/${encodeURIComponent(task)}`, {
      method: "PATCH",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ changes: { archived: true }, ...(reason.trim() ? { reason } : {}), actor: PAGE_ACTOR }),
    });
  } catch {
    return { ok: false, reason: "The task writer could not be reached; the task was not archived.", skill: "" };
  }
  if (response.ok) return { ok: true };
  const body = (await response.json().catch(() => ({}))) as { error?: string; skill?: string };
  return {
    ok: false,
    reason: body.error ?? `The task writer answered ${response.status}; the task was not archived.`,
    skill: body.skill ?? "",
  };
}

/** The confirm's document-level keys; none acts while the archive runs. */
export function archiveKey(key: string, ctrl: boolean, meta: boolean, busy: boolean): ArchiveAction | null {
  if (busy) return null;
  if (key === "Escape") return "cancel";
  if (key === "Enter" && (ctrl || meta)) return "confirm";
  return null;
}

/** The cards without the tasks archived here, so the card and its column's count drop before the next snapshot says so. */
export const withoutArchived = (tasks: KanbanTask[], gone: ReadonlySet<string>): KanbanTask[] =>
  gone.size ? tasks.filter((t) => !gone.has(t.id)) : tasks;

/** The dialog renders beside the task's Modal, which is keyed by the bare id; React reconciles keyed siblings together, so a shared key duplicates the Modal's node on every render. */
export const archiveDialogKey = (id: string) => `archive-${id}`;
