// The Star Map's View model (`GET /api/views/star-map/model`) as the page holds it, and one `TaskChange` of the Tasks
// stream applied to what a page holds.

import type { Card, Counts, StarStep, TaskChange, TaskEvent, TaskSummary, ViewModel } from ".";
import { keep } from "./same";
import { recount, settledOf, upsertCard, type GqlTask, type Held, type Read } from "./stream";

/** Where each page view that draws a View model reads it: the Star Map draws the built-in `star-map` View. */
export const VIEW_MODEL_URL = { "star-map": "/api/views/star-map/model" } as const;

/** Where the Star Map reads its In Progress level, when the level opens. */
export const PROGRESS_URL = "/api/views/in-progress/model";

/** Where the Star Map reads the rows a level on a machine draws, when the level opens: the first read holds only what the Board draws. */
export const levelRowsUrl = (machine: string) => `/api/views/star-map/machines/${encodeURIComponent(machine)}/model`;

/** Where the Star Map reads one task's rows with their whole trails, when the task is hovered or clicked. */
export const traceUrl = (task: string) => `/api/views/star-map/tasks/${encodeURIComponent(task)}/model`;

/** The newest steps a row's trail keeps. */
export const TRAIL = 5;

/** What a field a Card leaves out holds. */
const BLANK = {
  title: "", previousLane: null, phase: null, substate: null, skill: null, assignee: "", milestone: null, tier: "", type: "", source: "", impact: "", urgency: "",
  model: null, effort: null, labels: [], dependencies: [], waitingForRoom: null, sessionActivity: null, awaiting: null, frozen: null, startCriteria: [],
  pauseReason: "", worked: null, rel: { pull_requests: [] },
} satisfies Partial<TaskSummary>;

/** The Summary's fields no card draws, blanked so a write that moves only them leaves the card as it was. */
const UNDRAWN = { uuid: undefined, key: undefined, updatedAt: undefined, finishedDependencies: undefined, profile: undefined, kind: undefined, size: undefined, follows: undefined, criteria: undefined };

/** A Card, or a whole Summary, as the page holds a task. Spreads, not a filter over its fields: the first read builds every card. */
export function taskOfCard(card: Card): GqlTask {
  const { milestone, rel, ...t } = { ...BLANK, ...card, ...UNDRAWN };
  return { ...t, milestone: milestone ? { key: milestone } : null, prs: rel.pull_requests } as unknown as GqlTask;
}

export function readOfModel({ position, model }: ViewModel): Read {
  const star = model as Extract<ViewModel["model"], { stars: unknown }>;
  return {
    tasks: { position, items: (star.stars as Card[]).map(taskOfCard), settled: star.settled, milestoneDone: star.milestoneDone, archivedToday: star.archivedToday, machineTasks: [] },
    board: { taskPrefix: star.taskPrefix, roles: star.roles, machines: star.machines, layout: star.layout, review: star.review },
    counts: star.counts,
    recent: star.recent,
  } as Read;
}

/** A machine's move as the row the Task holds on it. */
function moveRow(held: Held, id: string, { machine, event, to, at, id: step }: TaskEvent): boolean {
  if (machine === "board") return false; // a lane move reaches the page as the Task's card
  const rows = held.others.get(machine) ?? new Map();
  const before = rows.get(id);
  // a change replayed over rows read after it was made: the row already holds its step
  if (before && (at < before.active || (at === before.active && before.state === to))) return false;
  held.others.set(machine, rows);
  // a trail the page read whole for a hover keeps every step; any other keeps the newest the View model sends
  const whole = (before?.trail?.length ?? 0) > TRAIL;
  const trail = [...(before?.trail ?? []), { state: to, event, at, ...(step ? { id: step } : {}) }];
  rows.set(id, {
    title: held.cards.get(id)?.title ?? id, model: "", ...before, id, task: id, state: to, active: at,
    steps: (before?.steps ?? 0) + 1, trail: whole ? trail : trail.slice(-TRAIL),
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
  const entry = settledOf({ id, state: card.state, at: card.entered ?? null, created: card.created ?? null, title: card.title, model: card.model, effort: card.effort ?? null, milestone: card.milestone ?? "", labels: card.labels ?? [] });
  held.done = recount(held.done, held.roles.final, held.settled[id], entry);
  held.settled = { ...held.settled, [id]: entry };
  return true;
}

/** `held` with one change of the Tasks stream applied; whether anything differs. */
export function foldTaskChange(held: Held, { id, event, card, counts, step }: TaskChange): boolean {
  const refreshed = counts ? recounted(held, counts) : false;
  if (event) return [moveRow(held, id, event), stepped(held, id, step)].some(Boolean) || refreshed;
  if (!card) return leave(held, id) || refreshed;
  const reopened = held.settled[id];
  if (reopened) {
    held.done = recount(held.done, held.roles.final, reopened, undefined);
    held.settled = Object.fromEntries(Object.entries(held.settled).filter(([task]) => task !== id));
  }
  const was = held.cards.get(id)?.step;
  const upserted = upsertCard(held, taskOfCard(card));
  return stepped(held, id, step === undefined ? was : step) || upserted || !!reopened || refreshed;
}

/** `held` with the Star Map's counts a change sent, whole; whether they differ. */
function recounted(held: Held, counts: Counts): boolean {
  const next = keep(held.counts, counts);
  const changed = next !== held.counts;
  held.counts = next;
  return changed;
}

/** `held` with the Task's card holding `step`, which a Star Map change sends; none sent leaves the card as it is. */
function stepped(held: Held, id: string, step: StarStep | null | undefined): boolean {
  const card = held.cards.get(id);
  if (!card || step === undefined || keep(card.step, step) === card.step) return false;
  held.cards.set(id, { ...card, step });
  return true;
}
