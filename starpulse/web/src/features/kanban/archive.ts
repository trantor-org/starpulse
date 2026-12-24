// Archiving a task from the task view: what the confirm warns about, the one request, and the cards an archive removes.
import { apiFetch } from "../../api/apiFetch";
import { refusalOf } from "../../api/refusal";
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

/** Archive one task by deleting it, recording `reason` as its comment when it is not empty; a refusal comes back as a value, never a throw. */
export async function postArchive(
  task: string,
  reason: string,
  fetcher: typeof apiFetch = apiFetch,
): Promise<ArchiveResult> {
  let response: Response;
  try {
    const said = reason.trim() ? `?reason=${encodeURIComponent(reason)}` : "";
    response = await fetcher(`/api/v1/tasks/${encodeURIComponent(task)}${said}`, { method: "DELETE" });
  } catch {
    return { ok: false, reason: "The task writer could not be reached; the task was not archived.", skill: "" };
  }
  if (response.ok) return { ok: true };
  const { message, skill } = await refusalOf(response);
  return {
    ok: false,
    reason: message ?? `The task writer answered ${response.status}; the task was not archived.`,
    skill,
  };
}

/** The confirm's document-level keys. */
export function archiveKey(key: string, ctrl: boolean, meta: boolean): ArchiveAction | null {
  if (key === "Escape") return "cancel";
  if (key === "Enter" && (ctrl || meta)) return "confirm";
  return null;
}

/** The cards without the tasks archived here, so the card and its column's count drop before the next snapshot says so. */
export const withoutArchived = (tasks: KanbanTask[], gone: ReadonlySet<string>): KanbanTask[] =>
  gone.size ? tasks.filter((t) => !gone.has(t.id)) : tasks;

/** The dialog renders beside the task's Modal, which is keyed by the bare id; React reconciles keyed siblings together, so a shared key duplicates the Modal's node on every render. */
export const archiveDialogKey = (id: string) => `archive-${id}`;
