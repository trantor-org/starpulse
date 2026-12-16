// A View model (`GET /api/views/{key}/model`: the Kanban's or the Star Map's) as the page holds it, and one `TaskChange` of the Tasks
// stream applied to it.

import type { Card, KanbanDerived, TaskChange, TaskEvent, TaskSummary, ViewModel } from ".";
import { keep } from "./same";
import { recount, settledOf, upsertCard, type GqlTask, type Held, type Read } from "./stream";

/** Where each page view reads its View model: the Star Map draws the built-in `star-map` View. */
export const VIEW_MODEL_URL = { kanban: "/api/views/kanban/model", "star-map": "/api/views/star-map/model" } as const;

/** Where the Star Map reads its In Progress level, when the level opens. */
export const PROGRESS_URL = "/api/views/in-progress/model";

/** The newest steps a row's trail keeps, as the View model sends it. */
const TRAIL = 5;

/** What a field a Card leaves out holds. */
const BLANK = {
  title: "", previousLane: null, phase: null, substate: null, skill: null, assignee: "", milestone: null, tier: "", type: "", source: "", impact: "", urgency: "",
  model: null, effort: null, labels: [], dependencies: [], waitingForRoom: null, sessionActivity: null, awaiting: null, frozen: null, startCriteria: [],
  pauseReason: "", worked: null, rel: { pull_requests: [] },
} satisfies Partial<TaskSummary>;

/** The Summary's fields no card draws, blanked so a write that moves only them leaves the card as it was. */
const UNDRAWN = { uuid: undefined, key: undefined, updatedAt: undefined, finishedDependencies: undefined, profile: undefined, kind: undefined };

/** A Card, or a change's whole Summary, as the page holds a task. Spreads, not a filter over its fields: the first read builds every card. */
function taskOfCard(card: Card): GqlTask {
  const { milestone, rel, ...t } = { ...BLANK, ...card, ...UNDRAWN };
  return { ...t, milestone: milestone ? { key: milestone } : null, prs: rel.pull_requests } as unknown as GqlTask;
}

/** The Kanban's derived values of its View model. */
const derivedOf = ({ stacks, holds, holders, outline, options, cross }: KanbanDerived): KanbanDerived => ({ stacks, holds, holders, outline, options, cross });

/** `held` with the derived values a change sent, each whole and a value that did not differ keeping its reference; whether anything differs. */
function adopt(held: Held, derived: KanbanDerived): boolean {
  const next = keep(held.derived, derivedOf(derived));
  const changed = next !== held.derived;
  held.derived = next;
  return changed;
}

export function readOfModel({ position, model }: ViewModel): Read {
  const cards = ("stars" in model ? model.stars : [...model.columns.flatMap((c) => c.stacks.flatMap((s) => s.cards)), ...model.off]) as Card[];
  return {
    tasks: { position, items: cards.map(taskOfCard), settled: model.settled, milestoneDone: model.milestoneDone, archivedToday: model.archivedToday, machineTasks: model.rows },
    board: { taskPrefix: model.taskPrefix, roles: model.roles, machines: model.machines, layout: "layout" in model ? model.layout : [], review: "review" in model ? model.review : null },
    columns: "columns" in model ? model.columns : [],
    derived: "columns" in model ? derivedOf(model) : undefined,
  } as Read;
}

/** A machine's move as the row the Task holds on it. */
function moveRow(held: Held, id: string, { machine, event, to, at, id: step }: TaskEvent): boolean {
  if (machine === "board") return false; // a lane move reaches the page as the Task's card
  const rows = held.others.get(machine) ?? new Map();
  const before = rows.get(id);
  held.others.set(machine, rows);
  rows.set(id, {
    title: held.cards.get(id)?.title ?? id, model: "", ...before, id, task: id, state: to, active: at,
    steps: (before?.steps ?? 0) + 1, trail: [...(before?.trail ?? []), { state: to, event, at, ...(step ? { id: step } : {}) }].slice(-TRAIL),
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
export function foldTaskChange(held: Held, { id, event, card, derived }: TaskChange): boolean {
  const refreshed = derived ? adopt(held, derived) : false;
  if (event) return moveRow(held, id, event) || refreshed;
  if (!card) return leave(held, id) || refreshed;
  const reopened = held.settled[id];
  if (reopened) {
    held.done = recount(held.done, held.roles.final, reopened, undefined);
    held.settled = Object.fromEntries(Object.entries(held.settled).filter(([task]) => task !== id));
  }
  return upsertCard(held, taskOfCard(card)) || !!reopened || refreshed;
}
