// One change of the Tasks stream applied to what a page holds.

import type { TaskEventV1 } from ".";
import { archivedLane, linksOf, recount, settledOf, upsertCard, type GqlTask, type Held } from "./pageStream";
import { streamedLinks } from "./streamedLinks";
import { taskWrites } from "./taskWrites";

/** The newest steps a row's trail keeps. */
export const TRAIL = 5;

/** One change of a Tasks stream as the page folds it: `id` the Task's key, `card` null when it left the list. */
export interface PageChange {
  id: string;
  event: Pick<TaskEventV1, "machine" | "event" | "to" | "at" | "id"> | null;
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
    // a row a list read brought says no count of its steps, so one more leaves it unsaid
    steps: before && before.steps === undefined ? undefined : (before?.steps ?? 0) + 1,
    trail: whole ? trail : trail.slice(-TRAIL),
  });
  return true;
}

/** The State whose settled Tasks count toward their milestone: an archived one never does. */
const completing = ({ roles }: Held) => roles.done ?? roles.final;

/** A Task that left the list: one that left from a finished State settles there, any other was archived just now. */
function leave(held: Held, id: string): boolean {
  const card = held.cards.get(id);
  if (!card) return false;
  held.cards.delete(id);
  held.pulls = Object.fromEntries(Object.entries(held.pulls).filter(([task]) => task !== id));
  const ended = card.state === held.roles.done || card.state === held.roles.final,
    state = ended ? card.state : archivedLane(held.roles);
  if (!state) return true;
  const entry = settledOf({
    id,
    state,
    at: ended ? (card.entered ?? null) : Date.now() / 1000,
    created: card.created ?? null,
    title: card.title,
    model: card.model,
    effort: card.effort ?? null,
    milestone: card.milestone ?? "",
    labels: card.labels ?? [],
  });
  held.done = recount(held.done, completing(held), held.settled[id], entry);
  held.settled = { ...held.settled, [id]: entry };
  return true;
}

/** `held` with one change of the Tasks stream applied; whether anything differs. */
export function foldTaskChange(held: Held, { id, event, card }: PageChange): boolean {
  if (event) return moveRow(held, id, event);
  if (!card) return leave(held, id);
  taskWrites.mark(card.id, card.updated);
  streamedLinks.mark(card.id, linksOf(card.dependencies));
  const reopened = held.settled[id];
  if (reopened) {
    held.done = recount(held.done, completing(held), reopened, undefined);
    held.settled = Object.fromEntries(Object.entries(held.settled).filter(([task]) => task !== id));
  }
  const upserted = upsertCard(held, card);
  return upserted || !!reopened;
}
