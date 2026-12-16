// What the Kanban draws from the held cards, outside its template: the Cards placed on the server's columns and narrowed by the
// Interaction state, and the hovered card's dependency chain. The groups, counts and options come from the server (`KanbanDerived`).
import type { Column as ViewColumn, KanbanDerived, Roles } from "../api";
import { LABEL, byId, filtered, roleOf, unheld, type Bucket, type Column, type KanbanTask, type Layout, type Prefs, type Stack } from "../features/kanban/kanbanModel";

/** The server's derived values before it has sent any. */
export const NO_DERIVED: KanbanDerived = { stacks: [], holds: {}, holders: [], outline: [], options: { assignees: [], milestones: [], labels: [] }, cross: {} };

/** The server's label counts that contain the word being typed (the last word of the bar, after a `label:` prefix), in the server's order. */
export function matchingLabels(labels: KanbanDerived["options"]["labels"], query: string): KanbanDerived["options"]["labels"] {
  const word = /\S+$/.exec(query)?.[0].toLowerCase().replace(LABEL, "") ?? "";
  return word ? labels.filter(({ label }) => label.toLowerCase().includes(word)) : [];
}

/** The lanes drawn as columns: the snapshot's `roles.lanes` as the server sends them, which it derives from the machine file (a native board's statuses when it has none). None before the snapshot arrives. */
export const columnsOf = (roles: Roles): string[] => roles.lanes ?? [];

/** How many of `tasks` the Kanban draws: the cards in its columns, none in the Done or Proposed lane. */
export const boardCount = (tasks: KanbanTask[], roles: Roles): number => {
  const lanes = columnsOf(roles);
  return tasks.filter((t) => lanes.includes(t.lane)).length;
};

/** The number in a key like `m-76`; a task with no milestone sorts below every one. */
const milestoneNumber = (milestone: string) => (milestone ? Number(/^m-(\d+)/.exec(milestone)?.[1] ?? 0) : -1);

/** The working lane's unheld tasks that the bar, assignee and milestone filters and the hidden folds leave on the board. */
export const unheldShown = (tasks: KanbanTask[], roles: Roles, prefs: Prefs) =>
  tasks.filter((t) => unheld(t, roles) && !prefs.hiddenTasks.has(t.id) && !prefs.hiddenMilestones.has(t.milestone) && filtered(t, prefs));

/** Whether the lane's tasks fold into stacks: the Waiting lane. */
export const stacked = (roles: Roles, lane: string) => lane === roles.waiting;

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

/**
 * A bucket's Waiting stacks as the server grouped them, narrowed to the cards that pass the filters: a stack keeps the members that pass
 * and stays one stack, whatever the filters hid of it. When its top is hidden the first member to pass draws as the top and `hiddenTop` names
 * the blocker the filters hid. A card the server grouped with none is a stack of its own. The stacks keep the bucket's order of their tops.
 */
function narrowed(inBucket: KanbanTask[], grouped: Map<string, KanbanDerived["stacks"][number]>): Stack[] {
  const here = new Map(inBucket.map((t) => [t.id, t])), placed = new Set<string>(), at = new Map(inBucket.map((t, i) => [t.id, i]));
  const stacks = inBucket.flatMap((t): Stack[] => {
    if (placed.has(t.id)) return [];
    const group = grouped.get(t.id);
    const members = (group?.members ?? [t.id]).flatMap((id) => here.get(id) ?? []);
    members.forEach((m) => placed.add(m.id));
    const links = new Map(members.map((m) => [m.id, (group?.links[m.id] ?? []).filter((id) => here.has(id))]));
    return [{ top: members[0], members, links, ...(group && members.length > 1 && !here.has(group.top) ? { hiddenTop: group.top } : {}) }];
  });
  return stacks.sort((a, b) => at.get(a.top.id)! - at.get(b.top.id)!);
}

/** Each visible Waiting task's Waiting blockers in other milestones that are visible too, from the server's unfiltered ones. */
function crossLinks(visible: KanbanTask[], cross: KanbanDerived["cross"]): Map<string, KanbanTask[]> {
  const here = new Map(visible.map((t) => [t.id, t]));
  const links = new Map<string, KanbanTask[]>();
  for (const t of visible) {
    const held = (cross[t.id] ?? []).flatMap((id) => here.get(id) ?? []);
    if (held.length) links.set(t.id, held);
  }
  return links;
}

/** The drawn columns: the server's, the changes since placed on them, narrowed to what the filters and the hidden folds leave. */
export function layout(tasks: KanbanTask[], names: Record<string, string>, roles: Roles, prefs: Prefs, server: ViewColumn[] = [], derived: KanbanDerived = NO_DERIVED): Layout {
  const lanes = columnsOf(roles);
  const drawn = tasks.filter((t) => lanes.includes(t.lane));
  const visible = drawn.filter((t) => !prefs.hiddenTasks.has(t.id) && !prefs.hiddenMilestones.has(t.milestone) && filtered(t, prefs));
  const shown = new Set(visible), placed = arranged(server, drawn, lanes);
  const grouped = new Map(derived.stacks.flatMap((s) => s.members.map((id): [string, KanbanDerived["stacks"][number]] => [id, s])));
  const columns = lanes.map((id): Column => {
    const buckets = placed.get(id)!.flatMap(({ milestone, tasks }): Bucket[] => {
      const inBucket = tasks.filter((t) => shown.has(t));
      return inBucket.length ? [{ milestone, tasks: inBucket, stacks: stacked(roles, id) ? narrowed(inBucket, grouped) : [], folded: prefs.folded.has(milestone) }] : [];
    });
    return { id, name: names[id] ?? id, role: roleOf(roles, id), count: buckets.reduce((n, b) => n + b.tasks.length, 0), buckets };
  });
  return {
    columns, cross: crossLinks(visible, derived.cross), shown: visible.length, total: drawn.length,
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

