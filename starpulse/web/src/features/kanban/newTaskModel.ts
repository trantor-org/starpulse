// Creating a task from the Kanban toolbar: the form's draft, the one request it sends, what the form holds after it, and its keys.
import { apiFetch, PAGE_ACTOR } from "../../api/apiFetch";
import { refusalOf } from "../../api/refusal";

/** The New task form as typed: labels and dependencies stay comma-separated text until the create, so a comma can be typed. */
export interface NewTaskDraft {
  title: string;
  outcome: string;
  why: string;
  currentState: string;
  /** One item per line. */
  scope: string;
  outOfScope: string;
  stopConditions: string;
  reach: string;
  data: string;
  undo: string;
  detect: string;
  blastNote: string;
  rollback: string;
  priority: string;
  impact: string;
  urgency: string;
  labels: string;
  milestone: string;
  kind: string;
  size: string;
  model: string;
  effort: string;
  dependencies: string;
  acceptanceCriteria: string[];
}

export const EMPTY_DRAFT: NewTaskDraft = {
  title: "",
  outcome: "",
  why: "",
  currentState: "",
  scope: "",
  outOfScope: "",
  stopConditions: "",
  reach: "",
  data: "",
  undo: "",
  detect: "",
  blastNote: "",
  rollback: "",
  priority: "",
  impact: "",
  urgency: "",
  labels: "",
  milestone: "",
  kind: "",
  size: "",
  model: "",
  effort: "",
  dependencies: "",
  acceptanceCriteria: [],
};

export type CreateResult = { ok: true; task: string } | { ok: false; reason: string; skill: string };

const split = (text: string, separator: string) =>
  text
    .split(separator)
    .map((v) => v.trim())
    .filter(Boolean);
const list = (text: string) => split(text, ",");

const bullets = (text: string) =>
  split(text, "\n")
    .map((item) => `- ${item}`)
    .join("\n");

/** The description the form's fields write, in the board's template order: a blank field leaves its section out, so the board's refusal names it. */
function descriptionBody(draft: NewTaskDraft): string {
  const axes = (["reach", "data", "undo", "detect"] as const)
    .map((axis) => `${axis} ${draft[axis] || "?"}`)
    .join(" · ");
  const radius = ["reach", "data", "undo", "detect", "blastNote"].some((key) => draft[key as keyof NewTaskDraft])
    ? `${axes}. ${draft.blastNote.trim()}`
    : "";
  const sections: [string, string][] = [
    ["Outcome", draft.outcome.trim()],
    ["Why", draft.why.trim()],
    ["Current State", draft.currentState.trim()],
    ["Scope", bullets(draft.scope)],
    ["Out of Scope", bullets(draft.outOfScope)],
    ["Blast Radius", radius],
    ["Rollback", draft.rollback.trim()],
    ["Stop Conditions", bullets(draft.stopConditions)],
  ];
  return sections
    .filter(([, body]) => body)
    .map(([name, body]) => `## ${name}\n\n${body}`)
    .join("\n\n");
}

/** The form field each template section is typed into. */
const REFUSABLE: Record<string, keyof NewTaskDraft> = {
  Outcome: "outcome",
  Why: "why",
  "Current State": "currentState",
  Scope: "scope",
  "Out of Scope": "outOfScope",
  "Blast Radius": "blastNote",
  Rollback: "rollback",
  "Stop Conditions": "stopConditions",
};

/** The draft field a refusal names, from the first form section its `description:` fault lists, such as `## Scope: missing list`; null when it names none. */
export function refusedField(reason: string | null): keyof NewTaskDraft | null {
  // only a form section's name counts: a rule's own message may hold `## ` ahead of the sections it lists
  const named = new RegExp(`\\bdescription: .*?## (${Object.keys(REFUSABLE).join("|")}): `).exec(reason ?? "");
  return named ? REFUSABLE[named[1]] : null;
}

/** The draft names at least one nonblank acceptance criterion, which the board requires of every task. */
export const hasCriterion = (draft: NewTaskDraft) => draft.acceptanceCriteria.some((v) => v.trim());

/** `POST /api/v1/tasks`'s body: the trimmed title, the page's actor, the description the fields write and every other field the draft filled, lists split and blank criteria dropped. */
export function createBody(draft: NewTaskDraft): Record<string, unknown> {
  const body: Record<string, unknown> = {
    description: descriptionBody(draft),
    title: draft.title.trim(),
    actor: PAGE_ACTOR,
  };
  for (const field of ["priority", "impact", "urgency", "milestone", "kind", "model", "effort"] as const) {
    if (draft[field].trim()) body[field] = draft[field].trim();
  }
  if (draft.size) body.size = Number(draft.size);
  for (const [field, values] of [
    ["labels", list(draft.labels)],
    ["dependencies", list(draft.dependencies)],
    ["acceptanceCriteria", draft.acceptanceCriteria.map((v) => v.trim()).filter(Boolean)],
  ] as const) {
    if (values.length) body[field] = values;
  }
  return body;
}

/** Ask the board to create the drafted task in its starting lane; a refusal comes back as a value, never a throw. */
export async function postCreate(draft: NewTaskDraft, fetcher: typeof apiFetch = apiFetch): Promise<CreateResult> {
  let response: Response;
  try {
    response = await fetcher("/api/v1/tasks", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify(createBody(draft)),
    });
  } catch {
    return { ok: false, reason: "The task writer could not be reached; the task was not created.", skill: "" };
  }
  if (response.ok) {
    const made = (await response.json().catch(() => null)) as { key?: string } | null;
    if (made?.key) return { ok: true, task: made.key };
  }
  const { message, skill } = response.ok ? { message: null, skill: "" } : await refusalOf(response);
  return {
    ok: false,
    reason: message ?? `The task writer answered ${response.status}; the task was not created.`,
    skill,
  };
}

/** What the form holds once `result` came back for `draft`: a created task empties it, a refused one keeps all of it and says why. */
export const createOutcome = (
  draft: NewTaskDraft,
  result: CreateResult,
): { draft: NewTaskDraft; refused: string | null; created: string | null } =>
  result.ok
    ? { draft: EMPTY_DRAFT, refused: null, created: result.task }
    : { draft, refused: result.reason, created: null };

/** The form's keys, as the task view's editor has them: Ctrl or Cmd+Enter creates, Escape cancels; none acts while a create runs. */
export const newTaskKey = (key: string, modified: boolean, busy: boolean): "submit" | "cancel" | null =>
  busy ? null : key === "Enter" && modified ? "submit" : key === "Escape" ? "cancel" : null;
