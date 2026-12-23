// The Kanban's derived values of the cards the page holds: the Waiting stacks, what each task holds, the tasks every
// Waiting chain ends at, the milestone outline, the filter menus' options and the Waiting blockers in other milestones.
// A dependency on one criterion of a task (`TASK-1#2`) names no card, so it holds nothing.
import type { KanbanDerived, OutlineRow, Roles } from "../../api";
import { byId, type KanbanTask } from "./kanbanModel";

/** The number in a key like `m-76`; a task with no milestone sorts below every one. */
export const milestoneNumber = (milestone: string) => (milestone ? Number(/^m-(\d+)/.exec(milestone)?.[1] ?? 0) : -1);

/** The dependency edges between open tasks: each task's open dependencies, and each task's Waiting dependents. */
export function edges(tasks: KanbanTask[], roles: Roles) {
  const open = new Set(tasks.filter((t) => t.lane !== roles.done).map((t) => t.id));
  const waitsOn = new Map<string, string[]>(),
    heldBy = new Map<string, string[]>();
  for (const t of tasks) {
    const deps = t.dependencies.filter((d) => open.has(d));
    if (t.lane === roles.done || !deps.length) continue;
    waitsOn.set(t.id, deps);
    if (t.lane === roles.waiting) for (const d of deps) heldBy.set(d, [...(heldBy.get(d) ?? []), t.id]);
  }
  return { waitsOn, heldBy };
}

/** Every task reachable from `id` along `next`, `id` itself left out, each once. */
export function reach(id: string, next: Map<string, string[]>): Set<string> {
  const seen = new Set<string>(),
    todo = [id];
  for (let at = todo.pop(); at !== undefined; at = todo.pop()) {
    for (const n of next.get(at) ?? []) {
      if (n === id || seen.has(n)) continue;
      seen.add(n);
      todo.push(n);
    }
  }
  return seen;
}

/** A milestone's Waiting tasks folded under their first blocker: of the Waiting dependencies in the bucket, the one that
 * unblocks first (lowest chain depth, then id). Only a stack of two or more is listed. */
function stacksOf(bucket: KanbanTask[]): KanbanDerived["stacks"] {
  const ids = new Set(bucket.map((t) => t.id));
  const links = new Map(bucket.map((t) => [t.id, t.dependencies.filter((d) => d !== t.id && ids.has(d))]));
  const depths = new Map<string, number>();
  const depthOf = (id: string, path: Set<string> = new Set()): number => {
    if (path.has(id)) return 0; // a cycle stops counting where it closes
    let depth = depths.get(id);
    if (depth === undefined)
      depths.set(id, (depth = Math.max(-1, ...links.get(id)!.map((d) => depthOf(d, new Set(path).add(id)))) + 1));
    return depth;
  };
  const unblocks = (a: string, b: string) => depthOf(a) - depthOf(b) || byId(a, b);
  const rootOf = (id: string, path: Set<string> = new Set()): string => {
    const first = path.has(id) ? undefined : [...links.get(id)!].sort(unblocks)[0];
    return first === undefined ? id : rootOf(first, path.add(id));
  };
  const members = new Map<string, string[]>();
  for (const id of links.keys()) {
    const top = rootOf(id);
    members.set(top, [...(members.get(top) ?? []), id]);
  }
  return [...members]
    .filter(([, of]) => of.length > 1)
    .map(([top, of]) => ({
      top,
      members: of.sort(unblocks),
      links: Object.fromEntries(of.filter((id) => links.get(id)!.length).map((id) => [id, links.get(id)!])),
    }));
}

/** `tasks` by `of`, in the order first named. */
function grouped(tasks: KanbanTask[], of: (t: KanbanTask) => string) {
  const groups = new Map<string, KanbanTask[]>();
  for (const t of tasks) (groups.get(of(t)) ?? groups.set(of(t), []).get(of(t))!).push(t);
  return groups;
}

const counted = (values: string[]) => {
  const counts = new Map<string, number>();
  for (const value of values) counts.set(value, (counts.get(value) ?? 0) + 1);
  return [...counts];
};

const text = (a: string, b: string) => (a < b ? -1 : a > b ? 1 : 0);

/** The milestones with a task not Done, by number, each counted as the milestone read says (its done Tasks the Board no
 * longer lists included), else from the cards. */
function outlineOf(tasks: KanbanTask[], roles: Roles, read: OutlineRow[]): OutlineRow[] {
  const counts = new Map(read.map((row) => [row.milestone, row]));
  const open = new Set(tasks.filter((t) => t.lane !== roles.done && t.milestone).map((t) => t.milestone));
  return [...open]
    .map(
      (milestone) =>
        counts.get(milestone) ?? {
          milestone,
          total: tasks.filter((t) => t.milestone === milestone).length,
          done: tasks.filter((t) => t.milestone === milestone && t.lane === roles.done).length,
        },
    )
    .filter((row) => row.done < row.total)
    .sort((a, b) => milestoneNumber(a.milestone) - milestoneNumber(b.milestone));
}

/** `milestones` is null until the counts are read, and the outline waits for them. */
export function kanbanDerived(tasks: KanbanTask[], roles: Roles, milestones: OutlineRow[] | null): KanbanDerived {
  const lanes = roles.lanes ?? [];
  const { waitsOn, heldBy } = edges(tasks, roles);
  const holds = new Map([...heldBy.keys()].map((id) => [id, reach(id, heldBy).size]));
  const ends = tasks
    .filter((t) => holds.get(t.id) && !(t.lane === roles.waiting && waitsOn.has(t.id)))
    .map((t) => t.id);
  const drawn = tasks.filter((t) => lanes.includes(t.lane));
  const waiters = tasks.filter((t) => t.lane === roles.waiting);
  const milestoneOf = new Map(waiters.map((t) => [t.id, t.milestone]));
  const cross = waiters.map((t): [string, string[]] => [
    t.id,
    t.dependencies.filter((d) => (milestoneOf.get(d) ?? t.milestone) !== t.milestone),
  ]);
  return {
    stacks: [...grouped(waiters, (t) => t.milestone).values()].flatMap(stacksOf),
    holds: Object.fromEntries(holds),
    holders: ends
      .sort((a, b) => holds.get(b)! - holds.get(a)! || byId(a, b))
      .map((id) => ({ id, holds: holds.get(id)! })),
    outline: milestones ? outlineOf(tasks, roles, milestones) : [],
    options: {
      assignees: counted(drawn.map((t) => t.assignee))
        .sort(([a, m], [b, n]) => Number(a === "") - Number(b === "") || n - m || text(a, b))
        .map(([value, count]) => ({ value, count })),
      milestones: counted(drawn.map((t) => t.milestone))
        .sort(([a], [b]) => milestoneNumber(b) - milestoneNumber(a))
        .map(([value, count]) => ({ value, count })),
      labels: counted(drawn.flatMap((t) => t.labels))
        .sort(([a, m], [b, n]) => n - m || text(a, b))
        .map(([label, count]) => ({ label, count })),
    },
    cross: Object.fromEntries(cross.filter(([, deps]) => deps.length)),
  };
}
