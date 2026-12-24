// A Task's Summary as the page holds it, and one `TaskChange` of the Tasks stream applied to what a page holds.

import type { TaskEvent, TaskSummary } from ".";
import { recount, settledOf, upsertCard, type GqlTask, type Held } from "./stream";

/** The newest steps a row's trail keeps. */
export const TRAIL = 5;

/** The Summary's fields no card draws, blanked so a write that moves only them leaves the card as it was. */
const UNDRAWN = {
  uuid: undefined,
  key: undefined,
  updatedAt: undefined,
  profile: undefined,
  size: undefined,
  follows: undefined,
};

/** A Summary as the page holds a task. Spreads, not a filter over its fields: the first read builds every card. */
export function taskOfSummary(summary: TaskSummary): GqlTask {
  const { milestone, rel, ...t } = { ...summary, ...UNDRAWN };
  return { ...t, milestone: milestone ? { key: milestone } : null, prs: rel.pull_requests } as unknown as GqlTask;
}

/** One change of a Tasks stream as the page folds it: `id` the Task's key, `card` null when it left the list. */
export interface PageChange {
  id: string;
  event: Pick<TaskEvent, "machine" | "event" | "to" | "at" | "id"> | null;
  card: GqlTask | null;
}

/** A machine's move as the row the Task holds on it. */
function moveRow(
  held: Held,
  id: string,
  { machine, event, to, at, id: step }: NonNullable<PageChange["event"]>,
): boolean {
  if (machine === "board") return false; // a lane move reaches the page as the Task's card
  const rows = held.others.get(machine) ?? new Map();
  const before = rows.get(id);
  // a change replayed over rows read after it was made: the row already holds its step
  if (before && (at < before.active || (at === before.active && before.state === to))) return false;
  held.others.set(machine, rows);
  // a trail the page read whole for a hover keeps every step; any other keeps only its newest TRAIL steps
  const whole = (before?.trail?.length ?? 0) > TRAIL;
  const trail = [...(before?.trail ?? []), { state: to, event, at, ...(step ? { id: step } : {}) }];
  rows.set(id, {
    title: held.cards.get(id)?.title ?? id,
    model: "",
    ...before,
    id,
    task: id,
    state: to,
    active: at,
    steps: (before?.steps ?? 0) + 1,
    trail: whole ? trail : trail.slice(-TRAIL),
  });
  return true;
}

/** A Task that left the list: one that left from a finished State counts toward its milestone, any other was archived. */
function leave(held: Held, id: string): boolean {
  const card = held.cards.get(id);
  if (!card) return false;
  held.cards.delete(id);
  held.pulls = Object.fromEntries(Object.entries(held.pulls).filter(([task]) => task !== id));
  if (card.state !== held.roles.done && card.state !== held.roles.final) {
    held.archived += 1;
    return true;
  }
  const entry = settledOf({
    id,
    state: card.state,
    at: card.entered ?? null,
    created: card.created ?? null,
    title: card.title,
    model: card.model,
    effort: card.effort ?? null,
    milestone: card.milestone ?? "",
    labels: card.labels ?? [],
  });
  held.done = recount(held.done, held.roles.final, held.settled[id], entry);
  held.settled = { ...held.settled, [id]: entry };
  return true;
}

/** `held` with one change of the Tasks stream applied; whether anything differs. */
export function foldTaskChange(held: Held, { id, event, card }: PageChange): boolean {
  if (event) return moveRow(held, id, event);
  if (!card) return leave(held, id);
  const reopened = held.settled[id];
  if (reopened) {
    held.done = recount(held.done, held.roles.final, reopened, undefined);
    held.settled = Object.fromEntries(Object.entries(held.settled).filter(([task]) => task !== id));
  }
  const upserted = upsertCard(held, card);
  return upserted || !!reopened;
}
