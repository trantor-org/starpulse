// The task view's model: the task's record drawn from its Detail, its own reads of moves, spend and rows, and the Move to menu's keyboard.
import type {
  AllowedTransitionsV1,
  CreateRequestV1,
  CriterionEvidence,
  NumberedCriterion,
  TaskDetailV1,
  TaskRecordFault,
  TaskSummaryV1,
} from "../../api/types.gen";
import { ago, fmtAt } from "../../shared/clock";
import { apiFetch, PAGE_ACTOR } from "../../api/apiFetch";
import { waitedKey } from "../../api/pageStream";
import { streamedLinks } from "../../api/streamedLinks";
import type { Incident, Roles, TaskSpend } from "../../api";
import { KANBAN_READS, tasksUrl } from "../../api/kanbanReads";
import { refusalOf } from "../../api/refusal";
import {
  PAGE_SIZE,
  dependencyOfV1,
  listed,
  listedRelations,
  milestoneKey,
  one,
  readMilestoneKeys,
  rowOfV1,
  waitOf,
  type Ask,
  type RowV1,
} from "../../api/v1";
import type { Judged } from "./move";
import { INCIDENT_LABEL, type KanbanTask } from "./kanbanModel";
import type { RawTask } from "../../api/types.gen";
import { lower, upper } from "../../shared/upper";

export interface Item {
  n: number;
  text: string;
  checked: boolean;
  /** What proves an acceptance criterion; absent from an item the page has yet to save. */
  proof?: NumberedCriterion["proof"];
  machine?: string | null;
  event?: string | null;
  /** Who or what met or struck it, and when (epoch seconds, as `instants.ts` reads an `at`); where a struck one went, none for one dropped, and the operator's words that approved it. */
  evidence?: (Omit<CriterionEvidence, "at"> & { at: number }) | null;
  /** A draft's alone, never sent: whether ✕ is pressed on a saved criterion, and why it is struck or rewritten. */
  cut?: boolean;
  why?: string;
}

/** One Start Criterion of a task as the board reader evaluates it: `status` is `met`, `unmet`, `error` or `not evaluated`, and `checked` an ISO time. */
export interface StartCriterion {
  id: string;
  kind: string;
  expr: string;
  cmp: string | null;
  want: unknown;
  status: string;
  observed: unknown;
  error: string | null;
  checked: string | null;
}

/** Every field of a task the view draws that the snapshot's small entry does not carry. */
export interface TaskRecord {
  title: string;
  /** The class of model and the effort the task's sessions run on; null when it names none. */
  model?: CreateRequestV1["model"];
  effort?: CreateRequestV1["effort"];
  priority: string;
  /** The board's tier (`regression`, `bug`, `standard` or `decide`), derived from the type and kind unless the task stores `regression`; empty on a task the board has not read. */
  tier?: string;
  /** The fields a task holds beside its labels, each null when it names none. */
  kind?: RawTask["kind"];
  size?: RawTask["size"];
  labels: string[];
  milestone: string;
  /** The files of the docs the task links, as the board writes them. Read-only: an edit never carries it. */
  documentation?: string[];
  /** The task's type (`story`); read-only, and absent from a record the board does not type. */
  type?: string;
  description: string;
  plan: string;
  notes: string;
  acceptanceCriteria: Item[];
  /** The description's Start Criteria with their results; absent from a record the board cannot evaluate. */
  start_criteria?: StartCriterion[];
  /** The link of the claiming session's latest Session Link line, empty when the board records none. Read-only: an edit never carries it. */
  session?: string;
  /** The session that filed the task (`created_by`), empty when the board records none. Read-only: an edit never carries it. */
  createdBy?: string;
  /** The lane as the board names it (`Done`). Read-only: a task moves through its moves, never an edit. */
  status?: string;
  /** The links the task cites, its pull requests among them. Read-only: an edit never carries it. */
  references?: string[];
  /** Covers the fields an edit may change, as they were read: an edit sends it back. Never a change. */
  etag?: string;
}

export interface TaskComment {
  created: string;
  text: string;
  author?: string;
}

export type TaskField = Exclude<
  keyof TaskRecord,
  "session" | "createdBy" | "documentation" | "status" | "references" | "etag"
>;
export interface TaskDiff {
  fields: TaskField[];
  base: Partial<TaskRecord>;
  changes: Partial<TaskRecord>;
}

const equal = (a: unknown, b: unknown) => JSON.stringify(a) === JSON.stringify(b);

/** The fields whose draft value differs, with exactly the matching values from the record that was opened. */
export function changedFields(base: TaskRecord, draft: TaskRecord): TaskDiff {
  const fields = (Object.keys(base) as (keyof TaskRecord)[]).filter(
    (field): field is TaskField => field !== "session" && field !== "etag" && !equal(base[field], draft[field]),
  );
  return {
    fields,
    base: Object.fromEntries(fields.map((field) => [field, base[field]])),
    changes: Object.fromEntries(fields.map((field) => [field, draft[field]])),
  };
}

/**
 * The draft's checklist over `fresh`. A row is the one the draft opened only while its words are unchanged, since a
 * removed row's number is given out again: any other row stands as another writer left it, and words the draft typed
 * over a row that has since gone or changed come back as a new one. A strike or rewrite not yet saved stays open.
 */
function rebasedItems(fresh: Item[], base: Item[], mine: Item[]): Item[] {
  const opened = new Map(base.map((item) => [item.n, item]));
  const drafted = new Map(mine.filter((item) => item.n).map((item) => [item.n, item]));
  const words = new Map(fresh.map((item) => [item.n, item.text]));
  const standing = fresh.map((item) => {
    const was = opened.get(item.n),
      draft = drafted.get(item.n);
    if (item.text !== was?.text || !draft) return item;
    const { text, cut, why } = draft;
    return { ...item, text, cut, why, checked: draft.checked === was.checked ? item.checked : draft.checked };
  });
  const added = mine.flatMap((item) => {
    if (!item.n) return [item];
    const was = opened.get(item.n)?.text;
    return item.text === was || words.get(item.n) === was ? [] : [{ n: 0, text: item.text, checked: false }];
  });
  return [...standing, ...added];
}

/** The draft over `fresh`, the task as it is now: what `mine` changed from `base`, a checklist item by item, and every other field as it stands. */
export function rebased(fresh: TaskRecord, base: TaskRecord, mine: TaskRecord): TaskRecord {
  const { changes } = changedFields(base, mine);
  const items = changes.acceptanceCriteria;
  if (items) changes.acceptanceCriteria = rebasedItems(fresh.acceptanceCriteria, base.acceptanceCriteria, items);
  return { ...fresh, ...changes };
}

/** Acceptance criteria newly checked in this draft; each needs evidence in the edit's recorded comment. */
export function newlyChecked(base: TaskRecord, draft: TaskRecord): number[] {
  const was = new Map(base.acceptanceCriteria.map((item) => [item.n, item.checked]));
  return draft.acceptanceCriteria.filter((item) => item.checked && !was.get(item.n)).map((item) => item.n);
}

const unproven = (base: TaskRecord, draft: TaskRecord, evidence: Record<number, string>): number[] =>
  newlyChecked(base, draft).filter((n) => !evidence[n]?.trim());

/** The one struck span an item's text opens with and the reason after it, as the board reads it (`~~text~~ reason`); null for an item not struck. */
export function strikeOf({ text }: Item): { text: string; reason: string } | null {
  const [lead, span, ...rest] = text.trim().split("~~");
  return lead === "" && span?.trim() && rest.length === 1 ? { text: span, reason: rest[0].trim() } : null;
}

const struck = (item: Item): boolean => strikeOf(item) !== null;

/** Whether nothing is left to do for a criterion: it is met or struck. */
export const resolved = (item: Item): boolean => item.checked || struck(item);

/** Whether a criterion is a sign-off the operator has yet to approve. */
export const openSignOff = (item: Item): boolean => upper(item.proof) === "SIGN_OFF" && !resolved(item);

/** What a draft does to the saved criterion `was`: `strike` it (✕, or its text cleared), `rewrite` it, or neither. */
export function deedOf(item: Item, was: Item | undefined): "strike" | "rewrite" | null {
  if (!was || struck(was)) return null;
  const text = item.text.trim();
  if (item.cut || !text) return "strike";
  return text === was.text.trim() ? null : "rewrite";
}

/** A strike marks one span, so neither the text it crosses out nor its reason may hold marks of their own. */
const unmarked = (text = ""): string => text.replaceAll("~~", "").trim();

/** The drafted checklist as it is saved, each strike and rewrite made, and the numbers of those with no reason. No saved criterion leaves the list: a rewrite strikes the old wording and adds the new one, with its proof, ahead of the other new rows. */
function withDeeds(base: Item[], draft: Item[]): { items: Item[]; unexplained: number[] } {
  const saved = new Map(base.map((item) => [item.n, item]));
  const unexplained: number[] = [];
  const reworded: Item[] = [];
  const top = Math.max(0, ...draft.map((item) => item.n));
  const rows = draft
    .filter((item) => item.n)
    .map(({ cut, why, ...item }) => {
      const was = saved.get(item.n);
      const deed = deedOf({ ...item, cut }, was);
      if (!was || !deed) return { ...item, text: was?.text ?? item.text };
      const reason = unmarked(why);
      if (!reason) unexplained.push(item.n);
      if (deed === "rewrite") {
        const { proof, machine, event } = was;
        reworded.push({ n: 0, text: item.text.trim(), checked: false, proof, machine, event });
      }
      // the board numbers new rows after the highest, in the order sent
      const to = deed === "rewrite" ? { n: top + reworded.length } : undefined;
      const evidence = { by: "operator", at: Date.now() / 1000, to } as NonNullable<Item["evidence"]>;
      return { ...item, text: `~~${unmarked(was.text)}~~ ${reason}`, checked: false, evidence };
    });
  // the board refuses a checklist item with no text, so a row added and left empty is not part of the write
  const added = draft.filter((item) => !item.n && item.text.trim());
  return { items: [...rows, ...reworded, ...added], unexplained };
}

/** A checklist's count: met of all, or `1 met · 2 struck` once a criterion is struck. */
export function checkCount(items: Item[]): string {
  const cut = items.filter(struck).length;
  const met = items.filter((item) => item.checked && !struck(item)).length;
  return cut ? `${met} met · ${cut} struck` : `${met}/${items.length}`;
}

/** A labelled criterion's text and the link it ends with, which is drawn on the line under it. */
export function linkOf(text: string): { text: string; link: string } {
  const [, before, link] = /^(.*\S)\s*(\[[^\]]+\]\(https?:[^)\s]+\))$/.exec(text.trim()) ?? [];
  return link ? { text: before, link } : { text, link: "" };
}

/** What became of a struck criterion: dropped, or where it went. */
export function wentTo({ evidence }: Item): string {
  const to = evidence?.to;
  if (!to) return "Dropped";
  return to.task ? `Moved to ${to.task} #${to.n}` : `Rewritten as #${to.n}`;
}

/** Who struck a criterion, by role, and the operator's approval of it; empty where neither is known. */
export function strikerLine({ evidence }: Item): string {
  const { by, words, citation } = evidence ?? {};
  const approval = words ? `“${words}”` : citation;
  return [(by === "agent" || by === "operator") && `by ${by}`, approval && `approved: ${approval}`]
    .filter(Boolean)
    .join(" · ");
}

/** What an event or sign-off criterion waits for, or what met it, in words: never its machine's or event's name. Empty for an open sign-off, whose button says it, for a struck one and for one met with no evidence. */
export function proofLine(item: Item, now: number): string {
  const merge = item.machine === "pull-request" && item.event === "PR_MERGED";
  if (!resolved(item))
    return upper(item.proof) === "EVENT" ? `Waiting for the ${merge ? "pull request to merge" : "event"}` : "";
  if (!item.evidence || struck(item)) return "";
  const age = ago(now - item.evidence.at);
  const what =
    upper(item.proof) === "SIGN_OFF" ? "Approved by operator" : merge ? "Pull request merged" : "Event arrived";
  return `${what} · ${age === "now" ? "just now" : `${age} ago`}`;
}

export type SaveResult =
  | { ok: true; changed: TaskField[]; record: TaskRecord }
  /** The criteria checked with no evidence, or struck or rewritten with no reason. */
  | { ok: false; missingEvidence: number[]; record: TaskRecord }
  /** `fresh` is the task read again after a stale edit: what the next save is made over. */
  | { ok: false; reason: string; skill: string; fields: TaskField[]; record: TaskRecord; fresh?: TaskRecord };

/** A checklist item as the writer takes it: one added in the editor carries n 0 until the board numbers it, so it is sent without a number. Its evidence is the board's to keep, except where a strike this edit makes went. */
function sentItem({ n, evidence, ...rest }: Item, base: Item[]): object {
  const was = base.find((item) => item.n === n);
  const to = was && !struck(was) && struck(rest as Item) ? evidence?.to : undefined;
  return { ...(n && { n }), ...rest, ...(to && { evidence: { to } }) };
}

const sentChanges = ({ acceptanceCriteria: items, ...changes }: Partial<TaskRecord>, base: Item[]): object => ({
  ...changes,
  ...(items && { acceptanceCriteria: items.map((item) => sentItem(item, base)) }),
});

/** One row of Activity or Comments: who wrote it, when (epoch seconds), its Markdown body, and for a checkpoint the criterion it verified and the command output it recorded. */
export interface ActivityEvent {
  key: string;
  at: number;
  kind: "checkpoint" | "system" | "comment";
  who: string;
  body: string;
  ac?: number;
  detail?: string;
}

const VERIFIED = /^Verified AC #(\d+):\s*/;
/** `checkpoint-ac --run` evidence, passed or not, is its command line, a blank line, then the output tail in a fence. */
const OUTPUT_FENCE = /^```\w*\n?|\n?```$/g;
const fold = (text: string) => {
  const cut = text.indexOf("\n\n```");
  const detail =
    cut < 0
      ? ""
      : text
          .slice(cut + 2)
          .trim()
          .replace(OUTPUT_FENCE, "")
          .trim();
  return { body: cut < 0 ? text : text.slice(0, cut), ...(detail && { detail }) };
};
const SESSION_LINK = /^\*\*Session Link:\*\* (\S+)/;
/** The harness logs every tool call a session makes, and a checkpoint step only echoes the comment that carries its evidence. */
const QUIET_MACHINE = "harness";
const QUIET_EVENT = "AC_CHECKPOINTED";
/** The fold the task actor's failures that moved no task draw in: they are actor history, no machine's steps. */
const FAULT_GROUP = "task-actor";

/** A comment as a row: `task checkpoint-ac` evidence, a session's claim and the board's own notes are activity; the rest is conversation. */
function commentRow(c: TaskComment, i: number): ActivityEvent {
  const row = {
    key: `c${i}`,
    at: Date.parse(c.created.replace(" ", "T")) / 1000 || 0,
    who: c.author ?? "agent",
    body: c.text,
  };
  const verified = VERIFIED.exec(c.text);
  if (verified)
    return { ...row, kind: "checkpoint", ac: Number(verified[1]), ...fold(c.text.slice(verified[0].length)) };
  const link = SESSION_LINK.exec(c.text)?.[1];
  if (link)
    return {
      ...row,
      kind: "system",
      body: `Claimed by session [\`${link
        .split("/")
        .pop()!
        .replace(/^session_/, "")
        .slice(0, 8)}\`](${link})`,
    };
  if (row.who.startsWith("starpulse/")) return { ...row, kind: "system", who: "starpulse" };
  return { ...row, kind: "comment", ...fold(c.text) };
}

/** One machine's lifecycle steps under Activity, oldest first, with the state it stands in and when it last moved. */
export interface MachineGroup {
  machine: string;
  state: string;
  at: number;
  steps: ActivityEvent[];
}

/** D4: Activity is the read-only record, oldest first (checkpoints, the claim), with each machine's lifecycle steps in a group of its own; Comments is everything people wrote. */
export function taskActivity(
  task: KanbanTask,
  comments: TaskComment[],
  faults: TaskRecordFault[] = [],
): { activity: ActivityEvent[]; machines: MachineGroup[]; comments: ActivityEvent[] } {
  const rows = comments.map(commentRow);
  const faulted = faults.map((run, i): ActivityEvent => ({
    key: `${FAULT_GROUP}${i}`,
    at: run.startedOn,
    kind: "system",
    who: FAULT_GROUP,
    body: run.reason,
  }));
  const groups = task.machines
    .filter((m) => m.machine !== QUIET_MACHINE)
    .map((m): MachineGroup => ({
      machine: m.machine,
      state: m.state,
      at: m.at,
      steps: m.trail
        .filter((s) => s.event !== QUIET_EVENT)
        .map((s, i): ActivityEvent => ({
          key: `${m.machine}${i}`,
          at: s.at,
          kind: "system",
          who: m.machine,
          body: `\`${s.event}\` → ${lower(s.state).replace(/_/g, " ")}`,
        })),
    }));
  if (faulted.length) groups.push({ machine: FAULT_GROUP, state: "faulted", at: faulted.at(-1)!.at, steps: faulted });
  return {
    activity: rows.filter((r) => r.kind !== "comment").sort((a, b) => a.at - b.at),
    machines: groups.filter((g) => g.steps.length > 0).sort((a, b) => a.steps[0].at - b.steps[0].at),
    comments: rows.filter((r) => r.kind === "comment"),
  };
}

/** Put a comment through the task's write route: a comment writes no field, so it needs no `etag`. */
export async function postComment(task: string, text: string, fetcher: typeof apiFetch = apiFetch): Promise<boolean> {
  try {
    const response = await fetcher(one(KANBAN_READS.task, task), {
      method: "PATCH",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ comment: text.trim(), actor: PAGE_ACTOR }),
    });
    return response.ok;
  } catch {
    return false;
  }
}

/** Approve a sign-off criterion as the page read it: empty once the board took it, else why it did not. */
export async function approveCriterion(
  task: string,
  { n, text }: Item,
  fetcher: typeof apiFetch = apiFetch,
): Promise<string> {
  let response: Response;
  try {
    response = await fetcher(one(KANBAN_READS.task, task), {
      method: "PATCH",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ changes: { approve: { n, text } }, actor: PAGE_ACTOR }),
    });
  } catch {
    return "The task writer could not be reached.";
  }
  if (response.ok) return "";
  const { reason, message } = await refusalOf(response);
  if (reason === "STALE_EDIT")
    return "Not approved: this criterion changed since you opened the task. Read it again, then approve.";
  return message ?? `The task writer answered ${response.status}.`;
}

/** Save one task diff. Validation happens before the sole request, and a refusal returns the caller's draft intact.
 * `planReason` says why a plan edit rewrites the plan; the board records it as a revision once work has begun and refuses the edit without one.
 * `signOffs` are the sign-off criteria the same write approves, as the page read them. */
export async function saveTask(
  task: string,
  base: TaskRecord,
  draft: TaskRecord,
  evidence: Record<number, string>,
  fetcher: typeof apiFetch = apiFetch,
  planReason = "",
  roles?: CriteriaLanes,
  signOffs: Item[] = [],
): Promise<SaveResult> {
  const diff = changedFields(base, draft);
  const checked = newlyChecked(base, draft);
  const missingEvidence = unproven(base, draft, evidence);
  if (missingEvidence.length) return { ok: false, missingEvidence, record: draft };
  if (!diff.fields.length) return { ok: true, changed: [], record: draft };
  const cutWhileMet = base.acceptanceCriteria.filter(
    (was) => was.checked && !struck(was) && draft.acceptanceCriteria.some((item) => item.n === was.n && struck(item)),
  );
  if (cutWhileMet.length) {
    // the board strikes a met criterion only once an earlier write has unchecked it
    const acceptanceCriteria = base.acceptanceCriteria.map((item) =>
      cutWhileMet.includes(item) ? { ...item, checked: false, evidence: undefined } : item,
    );
    const unchecked = await saveTask(task, base, { ...base, acceptanceCriteria }, {}, fetcher, "", roles);
    if (!unchecked.ok) return { ...unchecked, record: draft };
    const result = await saveTask(task, unchecked.record, draft, evidence, fetcher, planReason, roles);
    if (!("reason" in result)) return result;
    const numbers = cutWhileMet.map((item) => `#${item.n}`).join(", ");
    return { fresh: unchecked.record, ...result, reason: `${numbers} unchecked, but not struck: ${result.reason}` };
  }
  const reason = diff.fields.includes("plan") ? planReason.trim() : "";
  const changes = {
    ...sentChanges(diff.changes, base.acceptanceCriteria),
    ...(reason && { planReason: reason }),
    ...(signOffs.length > 0 && { approvals: signOffs.map(({ n, text }) => ({ n, text })) }),
  };
  const comment = checked.map((n) => `AC #${n}: ${evidence[n].trim()}`).join("\n");
  let response: Response;
  try {
    response = await fetcher(one(KANBAN_READS.task, task), {
      method: "PATCH",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ etag: base.etag, changes, comment, actor: PAGE_ACTOR }),
    });
  } catch {
    return {
      ok: false,
      reason: "The task writer could not be reached.",
      skill: "",
      fields: diff.fields,
      record: draft,
    };
  }
  if (response.ok) {
    const written = (await response.json().catch(() => ({}))) as { etag?: string };
    return { ok: true, changed: diff.fields, record: { ...draft, etag: written.etag ?? base.etag } };
  }
  const refused = await refusalOf(response);
  const refusal = {
    ok: false,
    reason: refused.message ?? `The task writer answered ${response.status}.`,
    skill: refused.skill,
    fields: diff.fields,
    record: draft,
  } as const;
  if (refused.reason !== "STALE_EDIT") return refusal;
  // the server's wording names the etag: the page names the fields of this edit that moved, having read the task again
  const fresh = await fetchRecord(task, fetcher, roles);
  const moved = fresh ? diff.fields.filter((field) => !equal(fresh[field], base[field])) : [];
  const read = (items: Item[]) => items.map(({ n, text }) => ({ n, text }));
  const unread =
    signOffs.length > 0 && fresh && !equal(read(fresh.acceptanceCriteria.filter(openSignOff)), read(signOffs));
  return {
    ...refusal,
    reason: unread
      ? "A sign-off changed since you opened the task. Read it again, then press again."
      : `${task} changed since it was opened${moved.length ? `: ${moved.join(", ")}` : ""}`,
    fields: moved.length ? moved : diff.fields,
    ...(fresh && { fresh }),
  };
}

/** The parts of the task the view edits one at a time, each owning the record fields its Save writes. */
export type Section = "title" | "description" | "acceptanceCriteria" | "plan" | "notes" | "details";
export const SECTION_FIELDS: Record<Section, TaskField[]> = {
  title: ["title"],
  description: ["description"],
  acceptanceCriteria: ["acceptanceCriteria"],
  plan: ["plan"],
  notes: ["notes"],
  details: ["kind", "size", "model", "effort", "tier", "labels", "milestone"],
};

/** How a section is named in its ✎ label and in the toast that confirms its save. */
export const SECTION_NAMES: Record<Section, string> = {
  title: "title",
  description: "description",
  acceptanceCriteria: "acceptance criteria",
  plan: "implementation plan",
  notes: "notes",
  details: "details",
};

/** Save one section: the guarded write carries that section's diff and nothing else the draft holds. A result's `record` is the base with that section applied. */
export async function saveSection(
  task: string,
  section: Section,
  base: TaskRecord,
  draft: TaskRecord,
  evidence: Record<number, string>,
  fetcher: typeof apiFetch = apiFetch,
  planReason = "",
  roles?: CriteriaLanes,
): Promise<SaveResult> {
  const scoped = {
    ...base,
    ...Object.fromEntries(SECTION_FIELDS[section].map((field) => [field, draft[field]])),
  } as TaskRecord;
  const { items, unexplained } = withDeeds(base.acceptanceCriteria, scoped.acceptanceCriteria);
  scoped.acceptanceCriteria = items;
  if (unexplained.length) {
    return { ok: false, missingEvidence: [...unexplained, ...unproven(base, scoped, evidence)], record: draft };
  }
  return saveTask(task, base, scoped, evidence, fetcher, planReason, roles);
}

export type EditAction = "save" | "cancel";

/** The open editor's document-level shortcuts. */
export function editKey(key: string, ctrl: boolean, meta: boolean): EditAction | null {
  if (key === "Escape") return "cancel";
  if (key === "Enter" && (ctrl || meta)) return "save";
  return null;
}

export const PRIORITIES = ["High", "Medium", "Low"];
/** The tier a task stores, each with the label its Select draws: blank derives it from the type and kind. */
export const TIERS: [string, string][] = [
  ["", "derived"],
  ["regression", "regression"],
];

/** The values the Details selects offer for the size, model and effort fields (doc-3051 D4); the kind's are the owner's list. */
export const FIELD_VALUES: { [F in "size" | "model" | "effort"]: NonNullable<TaskRecord[F]>[] } = {
  model: ["standard", "deep"],
  effort: ["low", "medium", "high", "xhigh", "max"],
  size: [1, 2, 3, 5, 8],
};
/** The label that asks for a Review task's merge once its pull request is ready. */
export const MERGE_LABEL = "automerge";
/** The label rule as the Add label control states it before anything is typed (doc-993 D11). */
export const LABEL_RULE = "kebab-case · 3 words · 24 chars · no dates or ids";

/** The prefixes a free-form label cannot take: each names a field Details draws above the labels. */
const LABEL_FIELD_NAMES = ["kind", "size", "area"];
const isArea = (label: string) => label.startsWith("area-");

/** A record's labels as Details draws them: the area (the first `area-` label, "" when none) and the free-form labels as chips. */
export function detailFields(labels: string[]): { area: string; chips: string[] } {
  return { area: labels.find(isArea)?.slice("area-".length) ?? "", chips: labels.filter((label) => !isArea(label)) };
}

/** The labels with the area set to `value`: its label replaced in place, any second one dropped, and none left for an empty value. */
export function setArea(labels: string[], value: string): string[] {
  const first = labels.findIndex(isArea);
  const next = value ? `area-${value}` : null;
  const rest = labels.map((label, i) => (isArea(label) ? (i === first ? next : null) : label));
  return (first < 0 && next ? [...rest, next] : rest).filter((label): label is string => label !== null);
}

/** Why the board would refuse a free-form `label`, in the words the control shows as it is typed; "" when it passes. */
export function labelRuleError(label: string): string {
  const field = LABEL_FIELD_NAMES.find((name) => label.startsWith(`${name}-`));
  if (field) return `${field}- is a field; set ${field} above.`;
  const words = label.split("-").length;
  const dated = /\d{3,}/.test(label);
  if (label.length > 24 || words > 3)
    return `"${label}" is ${label.length} chars, ${words} words; labels are 3 words, 24 chars at most.`;
  if (dated) return `"${label}" carries a date or id.`;
  if (!/^[a-z][a-z0-9]*(-[a-z0-9]+)*$/.test(label))
    return `"${label}" is not kebab-case: lowercase words joined by hyphens.`;
  return "";
}
/** The levels of a task's Impact and Urgency, which the scheduler's Priority matrix maps to a weight. */
export const LEVELS = ["high", "medium", "low"];

/** The members of a task's Detail the page draws, over `GET /api/v1/tasks/{id}`: the task's own fields, each once. Its moves, spend and trails are not among them. */
export interface TaskDetail {
  title: string;
  /** The lane's State id. */
  state: string;
  assignee: string;
  milestone: string | null;
  tier: string;
  type: string;
  kind: TaskRecord["kind"];
  size: TaskRecord["size"];
  /** The model and effort the task itself names, null for none: what an edit diffs against, not the board's default the card draws. */
  model: TaskRecord["model"];
  effort: TaskRecord["effort"];
  labels: string[];
  startCriteria: StoredCriterion[];
  archiveTime: number | null;
  description: string;
  plan: string;
  notes: string;
  references: string[];
  documentation: string[];
  criteria: Item[];
  planRevisions: number;
  rel: { incident: Incident | null };
  etag?: string;
}

/** A `FULL` task as the view holds it: the tasks and the milestone it names by key. */
export function detailOfV1(task: TaskDetailV1): TaskDetail {
  const { milestoneId, dependencies: _links, archivedOn, rel, ...fields } = task;
  const held = rel.incident;
  return {
    ...fields,
    milestone: milestoneKey(milestoneId) || null,
    archiveTime: archivedOn,
    rel: {
      incident: held && {
        source: held.source,
        openedAt: held.openedOn,
        finders: held.finders,
        topic: held.topic,
        failingPull: held.failingPull,
        fixPulls: held.fixPulls,
        parked: held.parkedKeys.map((key) => ({ key })),
      },
    },
  } as unknown as TaskDetail;
}

/** A Start Criterion as the task stores it: `subject` is what it waits on, `met` how one with a state stands, and no `gate` means the start gate. */
export interface StoredCriterion {
  id: string;
  kind: string;
  subject: string;
  gate?: string;
  met?: boolean;
}

/** The lanes that decide which Start Criteria are still in force. */
type CriteriaLanes = Pick<Roles, "done" | "waiting">;

/** The kinds only the Waiting lane holds a task on. */
const WAITS = ["EVENT", "MILESTONE"];
/** The kinds that record history and are no criterion. */
const RECORDS = ["PAST_ANSWER", "REJECTED_FINDING"];

/** The Start Criteria the rail draws: the start gate's but no record kind, none once the task is Done or archived, and no wait outside Waiting. */
function startCriteria(d: TaskDetail, roles?: CriteriaLanes): StartCriterion[] {
  if (d.archiveTime || upper(d.state) === upper(roles?.done ?? "")) return [];
  const outside = roles?.waiting && upper(d.state) !== upper(roles.waiting);
  return d.startCriteria
    .filter(
      (c) =>
        upper(c.gate ?? "start") === "START" &&
        !RECORDS.includes(upper(c.kind)) &&
        !(outside && WAITS.includes(upper(c.kind))),
    )
    .map(
      ({ id, kind, subject, met }) =>
        ({ id, kind, expr: subject, ...(met !== undefined && { status: met ? "met" : "unmet" }) }) as StartCriterion,
    );
}

const SESSION_LINE = /^\*\*Session Link:\*\* (?:local \w+ session `([^`]+)`|(\S+))/gm;

/** The link of the last Session Link line in `texts`, or "" when none names one. */
export const linkedSession = (texts: string[]): string =>
  texts
    .flatMap((text) => [...text.matchAll(SESSION_LINE)])
    .map((m) => m[1] || m[2])
    .at(-1) || "";

/** The record the view draws and an edit diffs against, from the Detail's fields; `roles` say which lane holds which Start Criteria. */
export function recordOf(d: TaskDetail, roles?: CriteriaLanes): TaskRecord {
  return {
    title: d.title,
    model: d.model,
    effort: d.effort,
    priority: "",
    tier: d.tier,
    kind: d.kind,
    size: d.size,
    labels: d.labels,
    milestone: d.milestone ?? "",
    documentation: d.documentation,
    type: d.type,
    description: d.description,
    plan: d.plan,
    notes: d.notes,
    acceptanceCriteria: d.criteria,
    start_criteria: startCriteria(d, roles),
    session: d.assignee || linkedSession([d.notes]),
    etag: d.etag,
    status: d.state,
    references: d.references,
  };
}

/** Milliseconds a Detail read may wait for the server's answer before it is aborted and counts as failed, so the modal shows its Retry rather than staying busy. */
export const DETAIL_TIMEOUT_MS = 15_000;

/**
 * One read of `url`'s JSON, bounded by `DETAIL_TIMEOUT_MS` over the request and its body: null when the server answered with no
 * readable body, undefined when no answer arrived (the request failed, timed out or was aborted).
 */
async function readJson<T>(url: string, fetcher: typeof apiFetch, signal?: AbortSignal): Promise<T | null | undefined> {
  const limit = new AbortController();
  const timer = setTimeout(() => limit.abort(), DETAIL_TIMEOUT_MS);
  try {
    const response = await fetcher(url, { signal: signal ? AbortSignal.any([signal, limit.signal]) : limit.signal });
    return response.ok ? await response.json() : null;
  } catch (error) {
    // a body that is not JSON was still answered
    return (error as Error).name === "SyntaxError" ? null : undefined;
  } finally {
    clearTimeout(timer);
  }
}

/** One read of the task `id`'s `route`: null when the board cannot read it or holds no such task, undefined as `readJson` is. */
const readTask = <T>(route: string, id: string, fetcher: typeof apiFetch, signal?: AbortSignal) =>
  readJson<T>(one(route, id), fetcher, signal);

/** Holds the key of the milestone `id` names before a Detail is drawn from it; false when that read fails. */
async function keyed(id: string | null, fetcher: typeof apiFetch): Promise<boolean> {
  const ask: Ask = async <T>(url: string) => (await readJson<T>(url, fetcher)) ?? undefined;
  try {
    await readMilestoneKeys(ask, [id]);
    return true;
  } catch {
    return false;
  }
}

/** The task's Detail from `GET /api/v1/tasks/{id}` (an archived task's too), or null as `readTask` is. */
export async function fetchDetail(
  id: string,
  fetcher: typeof apiFetch = apiFetch,
  signal?: AbortSignal,
): Promise<TaskDetail | null> {
  const task = await readTask<TaskDetailV1>(KANBAN_READS.task, id, fetcher, signal);
  return task && (await keyed(task.milestoneId, fetcher)) ? detailOfV1(task) : null;
}

/** What a dependency row draws of a task the board leaves out. */
export interface OffBoard {
  title: string;
  lane: string;
  owner: boolean;
}

/** The rows asked for in this tick, by key, which one list read answers. */
let pending: { keys: Set<string>; rows: Promise<Map<string, OffBoard>> } | null = null;

async function readOffBoard(keys: Set<string>, fetcher: typeof apiFetch): Promise<Map<string, OffBoard>> {
  const filter = [...keys].map((key) => `id = ${JSON.stringify(key)}`).join(" OR ");
  const ask: Ask = async <T>(url: string) => (await readJson<T>(url, fetcher)) ?? undefined;
  const read = await listed<TaskSummaryV1>(ask, tasksUrl(KANBAN_READS.tasks, [filter]), "tasks");
  return new Map(
    read.items.map((t) => [t.key, { title: t.title, lane: t.state, owner: t.labels.includes(INCIDENT_LABEL) }]),
  );
}

/** `key`'s title and lane, or null when the board holds no such task; rejects when the read failed. Every key asked for in one tick shares one list read. */
export async function fetchOffBoard(key: string, fetcher: typeof apiFetch = apiFetch): Promise<OffBoard | null> {
  if (!pending) {
    const keys = new Set<string>();
    const rows = Promise.resolve().then(() => {
      pending = null;
      return readOffBoard(keys, fetcher);
    });
    pending = { keys, rows };
  }
  pending.keys.add(key);
  return (await pending.rows).get(key) ?? null;
}

const relationsAsk =
  (fetcher: typeof apiFetch): Ask =>
  async <T>(url: string) =>
    (await readJson<T>(url, fetcher)) ?? undefined;

/** One thing a task waits on, as its relation names it. */
type Dependency = ReturnType<typeof dependencyOfV1>;

/** A task's links: what it waits on, the keys of the tasks that wait on the whole of it, met waits too, and the key of the one it follows. */
export interface TaskLinks {
  waits: Dependency[];
  holders: Set<string>;
  follows?: string;
}

/** The links of task `id` from its relations, both ends in one read; null when they could not be read. */
export async function fetchLinks(id: string, fetcher: typeof apiFetch = apiFetch): Promise<TaskLinks | null> {
  const key = JSON.stringify(id);
  try {
    const { items } = await listedRelations(relationsAsk(fetcher), `taskId=${key} OR relatedTaskId=${key}`);
    const waits = items.filter((r) => r.type === "WAITS_ON");
    return {
      waits: waits.filter((r) => r.taskKey === id).map((r) => dependencyOfV1(waitOf(r))),
      holders: new Set(waits.filter((r) => r.relatedTaskKey === id && r.criterion === null).map((r) => r.taskKey)),
      follows: items.find((r) => r.type === "FOLLOWS" && r.taskKey === id)?.relatedTaskKey,
    };
  } catch {
    return null;
  }
}

/** The read of every event the board machine declares for the task where it is, on one page of the route's largest size. */
export const transitionsUrl = (id: string) =>
  `${one(KANBAN_READS.transitions, "board")}?key=${encodeURIComponent(id)}&pageSize=500`;

/** The events `transitionsUrl` reads, judged for the page's operator, or null as `fetchDetail` is. */
export const fetchTransitions = async (id: string, fetcher: typeof apiFetch = apiFetch) =>
  (await readJson<Partial<AllowedTransitionsV1>>(transitionsUrl(id), fetcher))?.transitions ?? null;

/** The task's record, or null as `fetchDetail` is. */
export async function fetchRecord(
  id: string,
  fetcher: typeof apiFetch = apiFetch,
  roles?: CriteriaLanes,
): Promise<TaskRecord | null> {
  const detail = await fetchDetail(id, fetcher);
  return detail && recordOf(detail, roles);
}

/** The task's comments from their own read, oldest first, or null as `fetchDetail` is. index.html's early read asks the same first page. */
export async function fetchComments(id: string, fetcher: typeof apiFetch = apiFetch): Promise<TaskComment[] | null> {
  const ask: Ask = async <T>(url: string) => (await readJson<T>(url, fetcher)) ?? undefined;
  const url = `${one(KANBAN_READS.taskComments, id)}?pageSize=${PAGE_SIZE}`;
  const read = await listed<{ at: number; actor: string; text: string }>(ask, url, "comments").catch(() => null);
  return (
    read &&
    read.items.map(({ at, actor, text }) => ({
      created: new Date(at * 1000).toISOString(),
      text,
      ...(actor && { author: actor }),
    }))
  );
}

/** The comments reads started before their view mounted, by task. */
const commentsAhead = new Map<string, { at: number; read: Promise<TaskComment[] | null> }>();

/** Reads a linked task's comments through the answer index.html's head started, for the view's first open to take. */
export function readCommentsAhead(id: string, early: () => ReturnType<typeof apiFetch>): void {
  const fetcher: typeof apiFetch = (url, init) => (String(url).includes("pageToken") ? apiFetch(url, init) : early());
  commentsAhead.set(id, { at: Date.now(), read: fetchComments(id, fetcher) });
}

/** The task's comments: a read ahead no older than `READ_AHEAD_MS`, once, else a new one. */
export function openComments(id: string): Promise<TaskComment[] | null> {
  const ahead = commentsAhead.get(id);
  commentsAhead.delete(id);
  if (!ahead || Date.now() - ahead.at >= READ_AHEAD_MS) return fetchComments(id);
  return ahead.read.then((comments) => comments ?? fetchComments(id));
}

/** The rows of every machine but the board's, as the page's cards hold them. */
const machinesOf = (items: RowV1[]): KanbanTask["machines"] =>
  items
    .filter((r) => r.machine !== "board")
    .map(rowOfV1)
    .map(({ active, ...row }) => ({ ...row, at: active, trail: row.trail ?? [] }));

/** The task's row on each machine but the board, none with a trail, or null as `fetchDetail` is. */
export async function fetchRows(
  id: string,
  fetcher: typeof apiFetch = apiFetch,
): Promise<KanbanTask["machines"] | null> {
  const url = tasksUrl(one(KANBAN_READS.rows, "-"), [`taskId=${id}`]);
  const read = await readJson<{ rows?: RowV1[] }>(url, fetcher);
  // this read answers a row of no steps for each machine the task never ran on
  return read?.rows ? machinesOf(read.rows.filter((r) => r.steps)) : null;
}

/** What one open of a task draws over `GET /api/v1/tasks/{id}/record`: everything but its spend, read beside it. */
export interface TaskWhole {
  task: TaskDetail;
  rows: KanbanTask["machines"];
  /** The verdict on each column the task may move to. */
  moves: Judged[];
  milestone: MilestoneDoc | null;
  /** The docs the milestone's specs and the task's documentation name. */
  docs: DocSummary[];
  /** The task actor's failures that moved no task, oldest first. */
  faults: TaskRecordFault[];
}

/** `TaskWhole` as the server answers it. */
type WholeV1 = Omit<TaskWhole, "task" | "rows"> & { task: TaskDetailV1; rows: RowV1[] };

/** The task's spend, or null when the server cannot report it or as `fetchDetail` is. */
export async function fetchSpend(id: string, fetcher: typeof apiFetch = apiFetch): Promise<TaskSpend | null> {
  const read = await readTask<Partial<TaskSpend>>(KANBAN_READS.taskSpend, id, fetcher);
  return read?.phases ? (read as TaskSpend) : null;
}

/** The task's whole record in one read, null as `fetchDetail` is, or undefined when the record request got no answer. index.html's early read asks the same. */
export async function fetchWhole(
  id: string,
  fetcher: typeof apiFetch = apiFetch,
  signal?: AbortSignal,
): Promise<TaskWhole | null | undefined> {
  const read = await readTask<WholeV1>(KANBAN_READS.taskRecord, id, fetcher, signal);
  // a body without its task or rows is no record
  if (!read?.task || !read.rows || !(await keyed(read.task.milestoneId, fetcher)))
    return read === undefined ? undefined : null;
  return {
    ...read,
    task: detailOfV1(read.task),
    rows: machinesOf(read.rows),
  };
}

/**
 * The rows `read` for a task over those the view's stream `held`: one a machine, the read one unless the held one has moved since,
 * whose later steps then follow the read trail: a first load cuts a held trail short and a move builds only its own step.
 */
export function mergeRows(read: KanbanTask["machines"], held: KanbanTask["machines"]): KanbanTask["machines"] {
  const rows = new Map(held.map((r) => [r.machine, r]));
  for (const r of read) {
    const had = rows.get(r.machine);
    if (!had || r.at >= had.at) rows.set(r.machine, { ...had, ...r });
    else {
      const since = had.trail.filter((s) => s.at > r.at);
      rows.set(r.machine, {
        ...had,
        ...r,
        state: had.state,
        at: had.at,
        steps: (r.steps ?? 0) + since.length,
        trail: [...r.trail, ...since],
      });
    }
  }
  return [...rows.values()];
}

/** A task's milestone as its record read gives it. */
export interface MilestoneDoc {
  title: string;
  description: string;
  specs: string[];
}

/** A doc a task's record read names, without its body: `key` is the `doc-N` a board file names. */
export interface DocSummary {
  key: string;
  title: string;
  type: string;
}

/** One row of the rail's Docs: `id` is empty for a linked file the board does not serve, and such a row does not open. */
export interface DocLink {
  kind: "Milestone" | "Spec" | "Doc";
  id: string;
  title: string;
  openable: boolean;
}

export const fetchDoc = (id: string, fetcher: typeof apiFetch = apiFetch) =>
  readJson<DocSummary & { body: string }>(`/api/v1/docs/${encodeURIComponent(id)}`, fetcher);

/** The doc a board file name or a milestone's Spec bullet starts with (`doc-993 - Title.md`, `doc-993 — path`), else empty. */
const docId = (text: string): string => /^(doc-\d+)\b/.exec(text)?.[1] ?? "";

/**
 * The rail's Docs rows for a record: its milestone, that milestone's specs, then the docs it links, each doc once. A title is the
 * listed doc's, else the file's name; the milestone row opens once the milestone has been read.
 */
export function docLinks(
  record: Pick<TaskRecord, "milestone" | "documentation">,
  milestone: MilestoneDoc | null,
  docs: DocSummary[],
): DocLink[] {
  const listed = new Map(docs.map((d) => [d.key, d]));
  const specs = new Set((milestone?.specs ?? []).map(docId).filter(Boolean));
  const links: DocLink[] = record.milestone
    ? [
        {
          kind: "Milestone",
          id: record.milestone,
          title: milestone?.title ?? record.milestone,
          openable: milestone !== null,
        },
      ]
    : [];
  const seen = new Set<string>();
  for (const entry of [...specs, ...(record.documentation ?? [])]) {
    const name = entry.split("/").pop()!.replace(/\.md$/, "");
    const id = docId(name);
    if (id && seen.has(id)) continue;
    seen.add(id);
    const doc = listed.get(id);
    links.push({
      kind: specs.has(id) || upper(doc?.type) === "SPECIFICATION" ? "Spec" : "Doc",
      id,
      title: doc?.title ?? (name.replace(/^doc-\d+ - /, "") || name),
      openable: Boolean(doc),
    });
  }
  return links;
}

/** Milliseconds a record read ahead of its modal (the boot's read of a linked task) stays fresh enough for the modal to draw without reading again. */
export const READ_AHEAD_MS = 10_000;

/** A record read ahead: when it was asked for, the read, and its result once that has landed. */
export interface HeldDetail {
  at: number;
  lane?: string;
  read: Promise<TaskWhole | null | undefined>;
  got?: TaskWhole | null;
  /** The task's spend read, sent beside `read`. */
  spend: Promise<TaskSpend | null>;
  clicked?: boolean;
}

/**
 * Records read ahead of their modal (the boot's read of a linked task, a click's read of its card), so the modal waits on a read
 * already sent. A read is held for `READ_AHEAD_MS`, as fresh as a modal opened when it began.
 */
export class DetailCache {
  private held = new Map<string, HeldDetail>();
  constructor(
    private fetcher: typeof apiFetch = apiFetch,
    private clock: () => number = Date.now,
  ) {}

  /**
   * Read `id`'s record ahead with `fetcher` and its spend beside it, in `lane`, unless a fresh read of it is already held
   * for that lane. `fetcher` answers the record only: the boot's is the answer index.html's head already holds.
   */
  readAhead(id: string, fetcher: typeof apiFetch = this.fetcher, lane?: string): void {
    if (this.fresh(id, lane)) return;
    const read = fetchWhole(id, fetcher);
    const held: HeldDetail = { at: this.clock(), lane, read, spend: fetchSpend(id, this.fetcher) };
    void held.read.then((record) => {
      held.got = record;
    });
    this.held.set(id, held);
  }

  /** Send `id`'s read as a click opens its modal, unless a fresh one is held; a read ahead past that seeds the modal until it answers. */
  opening(id: string, lane: string): void {
    if (this.fresh(id, lane)) return;
    const got = this.last(id, lane)?.got;
    this.held.delete(id);
    this.readAhead(id, this.fetcher, lane);
    Object.assign(this.held.get(id)!, { got, clicked: true });
  }

  /** The fresh read held for `id`, or a new one: what a view that has no card for the task waits on, so the modal it opens finds that read held. */
  read(id: string): Promise<TaskWhole | null | undefined> {
    this.readAhead(id);
    return this.held.get(id)!.read;
  }

  /** The fresh read held for `id`, if any; with `lane`, only one read in that lane (its verdicts are the lane's). */
  fresh(id: string, lane?: string): HeldDetail | undefined {
    const held = this.last(id, lane);
    return held && this.clock() - held.at < READ_AHEAD_MS ? held : undefined;
  }

  /** The read held for `id` however old, to seed a modal that reads the record again anyway; with `lane`, only one read in that lane. */
  last(id: string, lane?: string): HeldDetail | undefined {
    const held = this.held.get(id);
    return held && (lane === undefined || held.lane === undefined || held.lane === lane) ? held : undefined;
  }

  /** Drop `id`'s read, once a save has made it stale. */
  forget(id: string): void {
    this.held.delete(id);
  }
}

export interface MenuState {
  open: boolean;
  on: number;
}
export interface MenuStep {
  state: MenuState;
  /** The index of the item chosen, when the key chose one. */
  pick: number | null;
  /** Whether the menu used the key, so the page must not: Escape closes only the menu, not the task view. */
  handled: boolean;
}

/** What a key does to a menu whose items are enabled as `enabled` says. */
export function menuKey(state: MenuState, key: string, enabled: boolean[]): MenuStep {
  const n = enabled.length;
  const shut: MenuState = { open: false, on: -1 };
  if (!state.open) {
    if (!n || (key !== "ArrowDown" && key !== "ArrowUp")) return { state, pick: null, handled: false };
    return { state: { open: true, on: key === "ArrowUp" ? n - 1 : 0 }, pick: null, handled: true };
  }
  switch (key) {
    case "Escape":
      return { state: shut, pick: null, handled: true };
    case "ArrowDown":
      return { state: { open: true, on: (state.on + 1) % n }, pick: null, handled: true };
    case "ArrowUp":
      return { state: { open: true, on: (state.on + n - 1) % n }, pick: null, handled: true };
    case "Enter":
    case " ":
      return enabled[state.on] ? { state: shut, pick: state.on, handled: true } : { state, pick: null, handled: true };
    case "Tab":
      return { state: shut, pick: null, handled: false };
    default:
      return { state, pick: null, handled: false };
  }
}

/** Write `text` to the clipboard; false when the browser refuses. A page served over plain http has no async clipboard, so a selection copy stands in. */
export async function copyToClipboard(
  text: string,
  clipboard: Pick<Clipboard, "writeText"> | undefined = globalThis.navigator?.clipboard,
): Promise<boolean> {
  try {
    if (clipboard) {
      await clipboard.writeText(text);
      return true;
    }
  } catch {
    // refused: fall back to a selection copy
  }
  if (typeof document === "undefined") return false;
  const box = document.createElement("textarea");
  box.value = text;
  box.style.cssText = "position:fixed;opacity:0";
  document.body.append(box);
  box.select();
  try {
    return document.execCommand("copy");
  } catch {
    return false;
  } finally {
    box.remove();
  }
}

/** A press on the dimmed scrim, not on the dialog above it, dismisses the modal. */
export const onScrim = (target: unknown, scrim: unknown): boolean => target === scrim;

/** Escape closes the modal, except in the edit form, whose own shortcuts own it. */
export const closesOnKey = (key: string, editing: boolean): boolean => key === "Escape" && !editing;

/** What the description's `start_criteria` block gives way to once the rail draws the criteria. */
export const CRITERIA_POINTER = "Start Criteria are drawn in the side panel, each with its result →";

/** The repo-relative path an inline-code span names (a checkout-absolute path loses its checkout prefix), or null when the span is not a file path. */
export function repoPath(code: string): string | null {
  const path = code.replace(/^\/home\/[^/]+\/[^/]+\/(?:\.claude\/worktrees\/[^/]+\/)?/, "");
  return /^\.?[\w@+-][\w.@+-]*(\/[\w.@+-]+)*\/[\w@+-][\w.@+-]*\.[A-Za-z0-9]+$/.test(path) && !path.includes("..")
    ? path
    : null;
}

/** The repository page (`https://host/owner/repo`) a task's first pull request lives in, or null when it has none. */
export function repoBase(prs: { url: string }[]): string | null {
  for (const pr of prs) {
    const found = /^(https?:\/\/[^/]+\/[^/]+\/[^/]+)\/pull\/\d+/.exec(pr.url);
    if (found) return found[1];
  }
  return null;
}

/** The sections that start open: the three that say what the task is for. */
export const opensByDefault = (name: string): boolean => /^(Outcome|Why|Scope)\b/i.test(name);

/** The `## ` sections a task's creation writes as its own bookkeeping; the dialog does not draw them. */
const CREATION_SECTIONS = ["Duplicate Search", "Duplicate Resolution", "ADR Needed"];

/** The body sections the dialog draws for a record: the description without its creation sections, and the notes without the claim marker. */
export function taskBody(record: TaskRecord): Pick<TaskRecord, "description" | "notes"> {
  let skip = false;
  let fence = false;
  const description: string[] = [];
  for (const line of record.description.split("\n")) {
    if (line.startsWith("```")) fence = !fence;
    else if (!fence && line.startsWith("## ")) skip = CREATION_SECTIONS.includes(line.slice(3).trim());
    if (!skip) description.push(line);
  }
  const notes = record.notes
    .split("\n")
    .filter((line) => !line.startsWith("**Assignee:**"))
    .join("\n");
  return { description: description.join("\n").trim(), notes: notes.trim() };
}

/** How many of the tasks a task holds the rail lists before it counts the rest. */
export const HOLDS_SHOWN = 6;

/** One task the rail's Dependencies section names: its id, its title and lane, or null for both when it is not on the board; `owner` when it owns an incident. */
export interface DepRow {
  id: string;
  title: string | null;
  lane: string | null;
  owner?: boolean;
  /** For a task not on the board, whether the open task's links are still being read, before its own title and lane are. */
  pending?: boolean;
}

/** What the open task waits on, as its relations name it; `pending` while they are still being read. */
export interface Waited {
  dependencies: Dependency[];
  pending: boolean;
}

/** A task's row among `tasks`, one not among them left to its own read, an incident's owner where `waited` says so. */
export function depRow(tasks: Map<string, KanbanTask>, waited?: Waited): (id: string) => DepRow {
  return (id) => {
    const key = waitedKey(id),
      found = tasks.get(key);
    if (found) return { id, title: found.title, lane: found.lane, owner: found.labels.includes(INCIDENT_LABEL) };
    const wait = waited?.dependencies.find((d) => d.task?.key === key);
    return { id, title: null, lane: null, owner: wait && upper(wait.kind) === "INCIDENT", pending: waited?.pending };
  };
}

/** What a task depends on, the incidents that parked it, and the tasks that depend on it (the first six, with how many more follow).
 * `holders` are those its relations name, the cards' own links standing in until they are read; a card the stream has
 * carried since says for itself. */
export function dependencyRows(
  tasks: KanbanTask[],
  task: KanbanTask,
  follows = "",
  waited?: Waited,
  holders?: ReadonlySet<string>,
): {
  parkedBy: (DepRow & { source: string })[];
  dependsOn: DepRow[];
  holds: DepRow[];
  follows: DepRow[];
  more: number;
} {
  const row = depRow(new Map(tasks.map((t) => [t.id, t])), waited);
  const held = tasks.filter((t) => {
    const streamed = streamedLinks.of(t.id);
    return streamed
      ? streamed.dependencies.includes(task.id)
      : (holders?.has(t.id) ?? t.dependencies.includes(task.id));
  });
  const parks = task.parks ?? [],
    parked = new Set(parks.map((p) => p.id));
  return {
    parkedBy: parks.map((p) => ({ ...row(p.id), source: p.source })),
    dependsOn: task.dependencies.filter((id) => !parked.has(id)).map(row),
    follows: follows ? [row(follows)] : [],
    holds: held.slice(0, HOLDS_SHOWN).map((t) => row(t.id)),
    more: Math.max(0, held.length - HOLDS_SHOWN),
  };
}

/** How many criteria are met. */
export const metCount = (criteria: StartCriterion[]): number =>
  criteria.filter((c) => upper(c.status) === "MET").length;

/** A `time()` criterion waits for a moment, not a measurement. */
const waitsForTime = (c: StartCriterion): boolean =>
  c.expr.replace(/\s/g, "") === "time()" && upper(c.cmp) === "AT_LEAST" && typeof c.want === "number";

/** `threshold · last value · checked <age>` for a criterion, or `opens <date MST>` for a `time()` one; parts it lacks are left out. */
export function criterionDetail(c: StartCriterion, now: number): string {
  const checked = c.checked ? Date.parse(c.checked) / 1000 : NaN;
  const threshold = waitsForTime(c)
    ? `opens ${fmtAt(c.want as number)} MST`
    : c.cmp
      ? `${lower(c.cmp).replace("_", " ")} ${String(c.want)}`
      : "";
  const last = upper(c.status) === "ERROR" || waitsForTime(c) || c.observed == null ? "" : `last ${String(c.observed)}`;
  return [threshold, last, Number.isNaN(checked) ? "" : `checked ${ago(now - checked)} ago`]
    .filter(Boolean)
    .join(" · ");
}

/** What one pull request put its CI through, counted by the D10 definitions: a run is a push, a rebase and a re-run are counted apart. */
export interface CiPull {
  number: number | null;
  url: string | null;
  runs: number;
  reruns: number;
  rebases: number;
  state: string;
}
export interface CiHistory {
  pulls: CiPull[];
  total: Pick<CiPull, "runs" | "reruns" | "rebases">;
}

const CI_COUNTED = { PUSHED: "runs", RERUN: "reruns", REBASED: "rebases" } as const;
/** A CI step's id is `ci:<pull url>:<kind>[:sha]`: the pull request it moved, as its url and number. */
const CI_PULL = /^ci:(.+\/pull\/(\d+))(?::|$)/;

/**
 * The CI history of a task from its `ci` machine's trail, or null when it is in no such machine. Each step names the pull request it
 * moved in its id, so a step counts on that pull request alone: a closed one the task no longer lists gets a row of its own (linked by
 * the url its id holds) and shifts no other's counts. A step with no id counts on the latest pull request, or on the task's newest.
 */
export function ciHistory(task: KanbanTask): CiHistory | null {
  const trail = task.machines.find((m) => m.machine === "ci")?.trail;
  if (!trail) return null;
  const newest = [...task.prs].sort((a, b) => b.number - a.number)[0];
  const pulls: CiPull[] = [];
  const pullOf = (number: number | null, url: string | null) => {
    let pull = pulls.find((p) => p.number === number);
    if (!pull) pulls.push((pull = { number, url, runs: 0, reruns: 0, rebases: 0, state: "" }));
    return pull;
  };
  for (const step of trail) {
    const named = CI_PULL.exec(step.id ?? "");
    const number = named ? Number(named[2]) : null;
    const listed = task.prs.find((p) => p.number === number);
    const pull = named
      ? pullOf(number, listed?.url ?? named[1])
      : (pulls.at(-1) ?? pullOf(newest?.number ?? null, newest?.url ?? null));
    const counted = CI_COUNTED[step.event as keyof typeof CI_COUNTED];
    if (counted) pull[counted]++;
    pull.state = step.state;
  }
  const sum = (key: keyof CiHistory["total"]) => pulls.reduce((n, p) => n + p[key], 0);
  return {
    pulls,
    total: { runs: sum("runs"), reruns: sum("reruns"), rebases: sum("rebases") },
  };
}

/**
 * The pull requests the CI trail names that the task's list does not (a closed one): the panel draws each as a row of
 * its own, closed unless its trail merged it, since a trail recorded before the ci machine had a closed state ends at
 * the last check it saw.
 */
export const unlistedPulls = (task: KanbanTask, history: CiHistory | null): CiPull[] =>
  (history?.pulls ?? [])
    .filter((c) => !task.prs.some((p) => p.number === c.number))
    .map((c) => (upper(c.state) === "MERGED" ? c : { ...c, state: "closed" }));

/** What the Session section draws for a task: the claiming session's link and id, and the line of the phase it is in. */
export interface SessionView {
  url: string;
  line: string;
  id: string;
}

/**
 * The session that holds `task`, or null when none does. A task in an `unheld` lane is held by no one, so the link an earlier
 * session left on it is ignored; the line is the phase the task is in and its age, empty for a task in none.
 */
export function sessionOf(
  task: KanbanTask,
  record: TaskRecord | null,
  now: number,
  unheld: boolean,
): SessionView | null {
  const url = unheld ? "" : (record?.session ?? "");
  if (!url) return null;
  const line = task.phase ? `${lower(task.phase.phase).replace(/_/g, " ")} · ${ago(now - task.phase.entered)} ago` : "";
  return {
    url,
    line,
    id: url
      .split("/")
      .pop()!
      .replace(/^session_/, ""),
  };
}
