// The Clusters chart's grouping: the open tasks of the list that link to one another, folded into sectors of connected work, each task
// nested under the blocker it waits on. `treemap.ts` lays the result out.
import type { ClusterBlocker, ClusterCell, ClusterSector, ClustersModel } from "../../api";
import { byId } from "../../shared/byId";
import { lower, upper } from "../../shared/upper";

/** What the chart reads of a listed task, which `id` names by its key. */
export interface ClusterTask {
  id: string;
  title: string;
  state: string;
  type: string;
  milestone?: string | null;
  dependencies: readonly { kind: string; task?: { id: string } | null; done: boolean }[];
}

type Links = ReadonlyMap<string, ReadonlySet<string>>;

const NONE: ReadonlySet<string> = new Set();

function reach(start: string, edges: Links): Set<string> {
  const seen = new Set<string>(),
    pending = [start];
  while (pending.length) {
    for (const found of edges.get(pending.pop()!) ?? NONE) {
      if (!seen.has(found)) {
        seen.add(found);
        pending.push(found);
      }
    }
  }
  seen.delete(start);
  return seen;
}

/** Drop the lowest id's parent in each cycle of `parent`, so every chain of parents ends at a root. */
function cutCycles(parent: Map<string, string>, order: readonly string[]) {
  const settled = new Set<string>();
  for (const start of order) {
    const path: string[] = [];
    let task = start;
    while (parent.has(task) && !settled.has(task)) {
      if (path.includes(task)) {
        parent.delete(path.slice(path.indexOf(task)).sort(byId)[0]);
        break;
      }
      path.push(task);
      task = parent.get(task)!;
    }
    for (const passed of path) settled.add(passed);
  }
}

const ranking = (cells: readonly ClusterCell[]): ClusterBlocker[] =>
  cells
    .filter((c) => c.held)
    .sort((a, b) => b.held - a.held || byId(a.id, b.id))
    .map(({ id, held }) => ({ id, held }));

const bySize = (a: ClusterCell, b: ClusterCell) => b.count - a.count || byId(a.id, b.id);

/** The milestone more than half of `members` share, else undefined. */
function shared(members: readonly ClusterTask[]): string | undefined {
  const counts = new Map<string, number>();
  for (const { milestone } of members) if (milestone) counts.set(milestone, (counts.get(milestone) ?? 0) + 1);
  return [...counts].find(([, count]) => count * 2 > members.length)?.[0];
}

/** The Clusters model of the listed `tasks`, its outlines still to be laid out: the `open` tasks (those not in a `closed` state), the
 * `linked` ones among them, the Biggest `blockers` of the board and the `sectors`.
 *
 * A task is linked when it waits on or is waited on by another open task but a retro; a finished (`done`) dependency, a retro's gate and a task no listed
 * task names (archived) draw none. Each linked task is placed once, under the blocker holding the most tasks (the lowest id on a tie), the
 * other blockers listed as `alternates`; a cycle is cut at the lowest id's parent. A sector is the linked tasks that connect through any
 * link: named by the milestone more than half of them share, else its largest root, and `incident` when it holds the owner of an incident a
 * task is parked on. `names` labels each state. */
export function foldClusters(
  tasks: readonly ClusterTask[],
  names: Readonly<Record<string, string>>,
  closed: readonly string[],
): ClustersModel {
  const shut = new Set<string>(closed.map(upper));
  const named = new Map<string, string>(Object.entries(names).map(([state, name]) => [upper(state), name]));
  const cards = new Map(tasks.filter((t) => !shut.has(upper(t.state))).map((t) => [t.id, t]));
  const drawn = new Set([...cards.values()].filter((t) => upper(t.type) !== "RETRO").map((t) => t.id));
  const blockers = new Map<string, Set<string>>(),
    waiters = new Map<string, Set<string>>(),
    owners = new Set<string>();
  const link = (edges: Map<string, Set<string>>, from: string, to: string) =>
    edges.get(from)?.add(to) ?? edges.set(from, new Set([to]));
  for (const id of drawn) {
    for (const { kind, task, done } of cards.get(id)!.dependencies) {
      const owner = task?.id;
      if (done || (upper(kind) !== "TASK" && upper(kind) !== "INCIDENT") || !owner || !drawn.has(owner) || owner === id)
        continue;
      link(blockers, id, owner);
      link(waiters, owner, id);
      if (upper(kind) === "INCIDENT") owners.add(owner);
    }
  }
  const linked = [...new Set([...blockers.keys(), ...waiters.keys()])].sort(byId);
  const below = new Map(linked.map((id) => [id, reach(id, waiters)]));
  const parent = new Map(
    [...blockers].map(([id, held]) => [
      id,
      [...held].sort((a, b) => below.get(b)!.size - below.get(a)!.size || byId(a, b))[0],
    ]),
  );
  cutCycles(parent, linked);
  const children = new Map<string, Set<string>>();
  for (const [id, over] of parent) link(children, over, id);
  const inside = new Map<string, ClusterCell[]>();

  const cell = (id: string): ClusterCell => {
    const held = [...(children.get(id) ?? NONE)].map(cell).sort(bySize);
    const card = cards.get(id)!,
      under = parent.get(id) ?? null,
      waits = [...(blockers.get(id) ?? NONE)].sort(byId);
    const count = held.reduce((sum, c) => sum + c.count, 1);
    const placed: ClusterCell = {
      id,
      title: card.title,
      state: card.state,
      lane: named.get(upper(card.state)) ?? lower(card.state),
      type: card.type,
      milestone: card.milestone || null,
      count,
      held: count - 1,
      heldDirect: held.length,
      waitsOn: waits,
      drawnUnder: under,
      alternates: waits.filter((w) => w !== under),
      upstream: [...reach(id, blockers)].sort(byId),
      downstream: [...below.get(id)!].sort(byId),
      blockers: [],
      polygon: [],
      own: null,
      drill: [],
      children: held,
    };
    inside.set(id, [placed, ...held.flatMap((c) => inside.get(c.id)!)]);
    placed.blockers = held.length ? ranking(inside.get(id)!) : [];
    return placed;
  };

  const cells = new Map(linked.filter((id) => !parent.has(id)).map((id) => [id, cell(id)]));
  const near = new Map(
    linked.map((id) => [id, new Set([...(blockers.get(id) ?? NONE), ...(waiters.get(id) ?? NONE)])]),
  );
  const sectors: ClusterSector[] = [],
    placed = new Set<string>();
  for (const start of linked) {
    if (placed.has(start)) continue;
    const members = [start, ...reach(start, near)];
    for (const id of members) placed.add(id);
    const roots = members.flatMap((id) => cells.get(id) ?? []).sort(bySize);
    sectors.push({
      id: roots[0].id,
      name: shared(members.map((id) => cards.get(id)!)) ?? roots[0].id,
      count: members.length,
      incident: members.some((id) => owners.has(id)),
      blockers: ranking(roots.flatMap((root) => inside.get(root.id)!)),
      polygon: [],
      drill: [],
      roots,
    });
  }
  sectors.sort((a, b) => b.count - a.count || byId(a.id, b.id));
  return {
    open: cards.size,
    linked: linked.length,
    blockers: ranking([...cells.keys()].flatMap((id) => inside.get(id)!)),
    sectors,
  };
}
