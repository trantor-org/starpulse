// What the Kanban computes from the held cards, outside its template: the Cards placed on the server's columns and narrowed by the
// Interaction state, the counts, the menus' options and the dependency chains.
import type { Column as ViewColumn, Roles } from "../api";
import type { Option } from "../shared/ChoiceMenu";
import { LABEL, byId, filtered, roleOf, unheld, type Bucket, type Column, type KanbanTask, type Layout, type Outline, type Prefs, type Stack } from "../features/kanban/kanbanModel";

/** The lanes drawn as columns: the snapshot's `roles.lanes` as the server sends them, which it derives from the machine file (a native board's statuses when it has none). None before the snapshot arrives. */
export const columnsOf = (roles: Roles): string[] => roles.lanes ?? [];

/** How many of `tasks` the Kanban draws: the cards in its columns, none in the Done or Proposed lane. */
export const boardCount = (tasks: KanbanTask[], roles: Roles): number => {
  const lanes = columnsOf(roles);
  return tasks.filter((t) => lanes.includes(t.lane)).length;
};

/** The number in a key like `m-76`; a task with no milestone sorts below every one. */
const milestoneNumber = (milestone: string) => (milestone ? Number(/^m-(\d+)/.exec(milestone)?.[1] ?? 0) : -1);

const options = (tasks: KanbanTask[], columns: string[], of: (t: KanbanTask) => string, order: (a: Option, b: Option) => number): Option[] => {
  const counts = new Map<string, number>();
  for (const t of tasks.filter((x) => columns.includes(x.lane))) counts.set(of(t), (counts.get(of(t)) ?? 0) + 1);
  return [...counts].map(([value, count]) => ({ value, count })).sort(order);
};
/** Busiest first, the unassigned after the named. */
export const assigneeOptions = (tasks: KanbanTask[], columns: string[]) =>
  options(tasks, columns, (t) => t.assignee, (a, b) => Number(a.value === "") - Number(b.value === "") || b.count - a.count || a.value.localeCompare(b.value));
/** Newest first, as the buckets run, with No milestone last. */
export const milestoneOptions = (tasks: KanbanTask[], columns: string[]) => options(tasks, columns, (t) => t.milestone, (a, b) => milestoneNumber(b.value) - milestoneNumber(a.value));


/**
 * The milestones with a task not Done, by milestone number; tasks with no milestone have no row. A completed task has left the Board for
 * `settled`, so it is counted in `completed`, each milestone's count of them, done, or finishing a task would shrink its milestone's total
 * instead of raising its done count.
 */
export function milestoneOutline(tasks: KanbanTask[], roles: Roles, completed: Record<string, number> = {}): Outline[] {
  const counts = new Map<string, Outline>();
  const count = (milestone: string, done: boolean, n = 1) => {
    const row = counts.get(milestone) ?? { milestone, done: 0, total: 0 };
    row.total += n;
    if (done) row.done += n;
    counts.set(milestone, row);
  };
  for (const t of tasks) if (t.milestone) count(t.milestone, t.lane === roles.done);
  for (const [milestone, n] of Object.entries(completed)) if (milestone && n > 0) count(milestone, true, n);
  return [...counts.values()].filter((r) => r.done < r.total).sort((a, b) => milestoneNumber(a.milestone) - milestoneNumber(b.milestone));
}

/** The labels containing the word being typed (the last word of the bar, after a `label:` prefix), most used first. */
export function labelSuggestions(tasks: KanbanTask[], query: string, columns: string[]): { label: string; count: number }[] {
  const word = /\S+$/.exec(query)?.[0].toLowerCase().replace(LABEL, "") ?? "";
  if (!word) return [];
  const counts = new Map<string, number>();
  for (const t of tasks.filter((x) => columns.includes(x.lane))) for (const l of t.labels) counts.set(l, (counts.get(l) ?? 0) + 1);
  return [...counts].filter(([l]) => l.toLowerCase().includes(word)).map(([label, count]) => ({ label, count })).sort((a, b) => b.count - a.count || a.label.localeCompare(b.label));
}

/** The working lane's unheld tasks that the bar, assignee and milestone filters and the hidden folds leave on the board. */
export const unheldShown = (tasks: KanbanTask[], roles: Roles, prefs: Prefs) =>
  tasks.filter((t) => unheld(t, roles) && !prefs.hiddenTasks.has(t.id) && !prefs.hiddenMilestones.has(t.milestone) && filtered(t, prefs));

/** Whether the lane's tasks fold into stacks: the Waiting lane. */
export const stacked = (roles: Roles, lane: string) => lane === roles.waiting;

/**
 * A bucket's Waiting tasks as stacks. A Waiting task folds under its first blocker: of its Waiting dependencies in the bucket, the one
 * that unblocks first (lowest chain depth, then id). A dependency in another milestone, or in another lane, does not stack.
 */
export function stacksOf(tasks: KanbanTask[]): Stack[] {
  const here = new Map(tasks.map((t) => [t.id, t]));
  const links = new Map(tasks.map((t) => [t.id, [] as string[]]));
  for (const t of tasks) {
    for (const d of t.dependencies) {
      if (d !== t.id && here.has(d)) links.get(t.id)!.push(d);
    }
  }
  const depth = new Map<string, number>();
  // a cycle stops counting where it closes
  const depthOf = (id: string, path: string[] = []): number => {
    if (path.includes(id)) return 0;
    let d = depth.get(id);
    if (d === undefined) depth.set(id, d = Math.max(-1, ...links.get(id)!.map((x) => depthOf(x, [...path, id]))) + 1);
    return d;
  };
  const first = (id: string) => [...links.get(id)!].sort((a, b) => depthOf(a) - depthOf(b) || byId(a, b))[0];
  const rootOf = (id: string, path: string[] = []): string => {
    const f = path.includes(id) ? undefined : first(id);
    return f === undefined ? id : rootOf(f, [...path, id]);
  };
  const roots = new Map(tasks.map((t) => [t.id, rootOf(t.id)]));
  return tasks.filter((t) => roots.get(t.id) === t.id).map((top) => ({
    top,
    members: tasks.filter((t) => roots.get(t.id) === top.id).sort((a, b) => depthOf(a.id) - depthOf(b.id) || byId(a.id, b.id)),
    links,
  }));
}

/** Each Waiting task's Waiting dependencies in other milestones, among `visible` cards: they cannot stack, so the card links to each instead. */
export function crossOf(visible: KanbanTask[], roles: Roles): Map<string, KanbanTask[]> {
  const waiting = new Map(visible.filter((t) => t.lane === roles.waiting).map((t) => [t.id, t]));
  const cross = new Map<string, KanbanTask[]>();
  for (const t of waiting.values()) {
    const held = t.dependencies.map((d) => waiting.get(d)).filter((d): d is KanbanTask => d !== undefined && d.milestone !== t.milestone);
    if (held.length) cross.set(t.id, held);
  }
  return cross;
}

/** The stack a task sits in, when it has company. */
export const stackOf = (l: Layout, id: string): Stack | undefined =>
  l.columns.flatMap((c) => c.buckets).flatMap((b) => b.stacks).find((s) => s.members.length > 1 && s.members.some((t) => t.id === id));

/** A column's Cards by milestone, in display order. */
type Placed = { milestone: string; tasks: KanbanTask[] }[];

/** Whether `a` is drawn above `b` in a milestone's stack: the last entered first, then the higher id. */
const above = (a: KanbanTask, b: KanbanTask) => (b.entered - a.entered || byId(b.id, a.id)) < 0;

/** Put `t` where it belongs among `stacks`: the newest milestone first and none last, the last entered first. */
function place(stacks: Placed, t: KanbanTask) {
  let stack = stacks.find((s) => s.milestone === t.milestone);
  if (!stack) {
    const at = stacks.findIndex((s) => milestoneNumber(s.milestone) < milestoneNumber(t.milestone));
    stack = { milestone: t.milestone, tasks: [] };
    stacks.splice(at < 0 ? stacks.length : at, 0, stack);
  }
  const at = stack.tasks.findIndex((other) => above(t, other));
  stack.tasks.splice(at < 0 ? stack.tasks.length : at, 0, t);
}

/**
 * The lanes' Cards where the server's columns put them. The server grouped and ordered the first read; a Card since moved, added or gone
 * is placed or dropped here, and every other keeps the server's place.
 */
function arranged(server: ViewColumn[], tasks: KanbanTask[], lanes: string[]): Map<string, Placed> {
  const held = new Map(tasks.map((t) => [t.id, t])), kept = new Set<string>();
  const placed = new Map(lanes.map((lane): [string, Placed] => {
    const stacks = (server.find((c) => c.state === lane)?.stacks ?? []).map(({ milestone, cards }) => ({
      milestone: milestone ?? "",
      tasks: cards.flatMap((card) => {
        const t = held.get(card.id);
        if (!t || t.lane !== lane || t.milestone !== (milestone ?? "") || t.entered !== (card.entered ?? 0)) return [];
        kept.add(t.id);
        return [t];
      }),
    }));
    return [lane, stacks];
  }));
  for (const t of tasks) if (!kept.has(t.id) && placed.has(t.lane)) place(placed.get(t.lane)!, t);
  return placed;
}

/** The drawn columns: the server's, the changes since placed on them, narrowed to what the filters and the hidden folds leave. */
export function layout(tasks: KanbanTask[], names: Record<string, string>, roles: Roles, prefs: Prefs, server: ViewColumn[] = []): Layout {
  const lanes = columnsOf(roles);
  const drawn = tasks.filter((t) => lanes.includes(t.lane));
  const visible = drawn.filter((t) => !prefs.hiddenTasks.has(t.id) && !prefs.hiddenMilestones.has(t.milestone) && filtered(t, prefs));
  const shown = new Set(visible), placed = arranged(server, drawn, lanes);
  const columns = lanes.map((id): Column => {
    const buckets = placed.get(id)!.flatMap(({ milestone, tasks }): Bucket[] => {
      const inBucket = tasks.filter((t) => shown.has(t));
      return inBucket.length ? [{ milestone, tasks: inBucket, stacks: stacked(roles, id) ? stacksOf(inBucket) : [], folded: prefs.folded.has(milestone) }] : [];
    });
    return { id, name: names[id] ?? id, role: roleOf(roles, id), count: buckets.reduce((n, b) => n + b.tasks.length, 0), buckets };
  });
  return {
    columns, cross: crossOf(visible, roles), shown: visible.length, total: drawn.length,
    hidden: prefs.hiddenMilestones.size + prefs.hiddenTasks.size,
  };
}

/** Why task `id` has no card in view: Done, hidden, its milestone hidden, filtered out or folded away; null when its card is drawn. */
export function whyHidden(tasks: KanbanTask[], roles: Roles, prefs: Prefs, id: string): string | null {
  const t = tasks.find((x) => x.id === id);
  if (t && t.lane === roles.done) return "Done";
  if (!t || !columnsOf(roles).includes(t.lane)) return "not on the board";
  if (prefs.hiddenTasks.has(id)) return "hidden";
  if (prefs.hiddenMilestones.has(t.milestone)) return "its milestone is hidden";
  if (!filtered(t, prefs)) return "filtered out";
  return prefs.folded.has(t.milestone) ? "in a folded milestone" : null;
}

/** The dependency edges between open tasks: each task's open dependencies, and each task's Waiting dependents. */
function edges(tasks: KanbanTask[], roles: Roles) {
  const open = new Set(tasks.filter((t) => t.lane !== roles.done).map((t) => t.id));
  const waitsOn = new Map<string, string[]>(), heldBy = new Map<string, string[]>();
  for (const t of tasks) {
    const deps = t.dependencies.filter((d) => open.has(d));
    if (t.lane === roles.done || !deps.length) continue;
    waitsOn.set(t.id, deps);
    if (t.lane === roles.waiting) for (const d of deps) heldBy.set(d, [...(heldBy.get(d) ?? []), t.id]);
  }
  return { waitsOn, heldBy };
}

/** Every task reachable from `id` along `next`, `id` itself left out, each once. */
function reach(id: string, next: Map<string, string[]>): Set<string> {
  const seen = new Set<string>(), todo = [id];
  for (let at = todo.pop(); at !== undefined; at = todo.pop()) {
    for (const n of next.get(at) ?? []) {
      if (n === id || seen.has(n)) continue;
      seen.add(n);
      todo.push(n);
    }
  }
  return seen;
}

/** A task's chain: the Waiting tasks it holds and the open tasks it waits on, both transitively. */
export function chainOf(tasks: KanbanTask[], id: string, roles: Roles): { holds: Set<string>; waitsOn: Set<string> } {
  const e = edges(tasks, roles);
  return { holds: reach(id, e.heldBy), waitsOn: reach(id, e.waitsOn) };
}

/** Where each card sits in the hovered card's chain: the hovered card itself ("alone" when its chain is empty), a Waiting task it holds, an open task it waits on. */
export function chainRole(tasks: KanbanTask[], hovered: string, roles: Roles): (id: string) => "self" | "alone" | "holds" | "waits" | undefined {
  const c = chainOf(tasks, hovered, roles);
  const self = c.holds.size || c.waitsOn.size ? "self" : "alone";
  return (id) => (id === hovered ? self : c.holds.has(id) ? "holds" : c.waitsOn.has(id) ? "waits" : undefined);
}

/** How many Waiting tasks each task holds: those that depend on it while it is not Done, directly or through other Waiting tasks, each counted once. */
export function holdCounts(tasks: KanbanTask[], roles: Roles): Map<string, number> {
  const { heldBy } = edges(tasks, roles);
  return new Map([...heldBy.keys()].map((id) => [id, reach(id, heldBy).size]));
}

/** The tasks at the bottom of the Waiting chains, most held first: each holds Waiting work and is not itself waiting on open work. */
export function holders(tasks: KanbanTask[], roles: Roles, counts = holdCounts(tasks, roles)): { task: KanbanTask; holds: number }[] {
  return tasks
    .filter((t) => (counts.get(t.id) ?? 0) > 0 && !(t.lane === roles.waiting && t.openDeps > 0))
    .map((task) => ({ task, holds: counts.get(task.id)! }))
    .sort((a, b) => b.holds - a.holds || byId(a.task.id, b.task.id));
}
