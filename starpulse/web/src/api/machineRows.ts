// What happened in the machines, as the rows the page draws: `GET /api/v1/machines/{name}/history` answers events, newest first.
import type { GraphMachine, MachineHistoryEntryV1 } from ".";
import type { GqlRow } from "./pageStream";
import { listed, one, type Ask } from "./v1";

/** The history of one machine, or with `-` in place of its name of every one. */
export const HISTORY_PATH = "/api/v1/machines/{name}/history";

/** The most entries a page of the list holds. `index.html` spells it. */
const HISTORY_PAGE = 500;

/** Whether `drawn` keeps its history. A thing on a machine that keeps none has one entry, where it is now, which is no
 * step of a path. */
export const keepsHistory = (drawn: Partial<GraphMachine> | undefined) => !drawn?.stateOnly;

const entriesOf = (ask: Ask, machine: string, filter: string) =>
  listed<MachineHistoryEntryV1>(
    ask,
    `${one(HISTORY_PATH, machine)}?pageSize=${HISTORY_PAGE}&filter=${encodeURIComponent(filter)}`,
    "history",
  );

/** The row of the thing `entry` is the newest of: tied to its Task, or a run of none. */
const rowOf = ({ machine, key, taskId, from, to, occurredOn }: MachineHistoryEntryV1): GqlRow =>
  ({
    machine,
    id: key,
    task: taskId ? key : null,
    title: key,
    model: "",
    state: to,
    from,
    active: occurredOn,
  }) as GqlRow;

/** Where each thing `filter` keeps is now on `machine` (`-`: every one), and the stream position; throws when a page is
 * refused. A thing whose state was not recorded has no row. */
export async function newestRows(ask: Ask, machine: string, filter: string) {
  // `index.html` spells `latest=true` encoded in the first read it sends
  const { position, items } = await entriesOf(ask, machine, `${filter} AND latest=true`);
  return { position, items: items.filter((e) => e.to).map(rowOf) };
}

/** The most Tasks one read names: a request line holds only so many. */
const NAMED = 100;

/** Where the Tasks `ids` are now on `machine`, those it ever placed. */
export async function namedRows(ask: Ask, machine: string, ids: string[]): Promise<GqlRow[]> {
  const filters = Array.from({ length: Math.ceil(ids.length / NAMED) }, (_, i) =>
    ids
      .slice(i * NAMED, (i + 1) * NAMED)
      .map((id) => `taskId=${id}`)
      .join(" OR "),
  );
  const reads = await Promise.all(filters.map((filter) => newestRows(ask, machine, filter)));
  return reads.flatMap((read) => read.items);
}

/** Whether `entry` is a step of its machine, as the server rules it: it moved the task, or `machines` declare the event from
 * where it was and do not count it as no step. */
function steps({ machine, event, from, to }: MachineHistoryEntryV1, machines: readonly GraphMachine[]) {
  const drawn = machines.find((m) => m.name === machine);
  // a task with no earlier state began in the machine's first
  const before = from ?? (machine === "board" ? null : drawn?.states.find((s) => s.initial)?.id) ?? null;
  if (before !== to) return true;
  if (machine === "board") return false;
  if (!drawn) return true;
  return !drawn.unstepped?.includes(event) && drawn.transitions.some((t) => t.event === event && t.source === before);
}

/** The rows of the task `id` on `machine` (absent: on every one), each with its trail, oldest step first, and the state its
 * last step left; throws when a page is refused. The Board's row, its trail the lanes the task entered, is there even when
 * no lane was recorded. */
export async function trailRows(
  ask: Ask,
  id: string,
  machine: string | undefined,
  machines: readonly GraphMachine[],
): Promise<GqlRow[]> {
  const { items } = await entriesOf(ask, machine || "-", `taskId=${id}`);
  const byMachine = new Map<string, MachineHistoryEntryV1[]>();
  for (const entry of items.filter((e) => e.to).reverse()) {
    const held = byMachine.get(entry.machine);
    if (held) held.push(entry);
    else byMachine.set(entry.machine, [entry]);
  }
  const rows = [...byMachine.values()].map((entries): GqlRow => {
    // the one entry of a machine with no history is what its card says, whether or not it moved
    const drawn = machines.find((m) => m.name === entries[0].machine);
    const kept = keepsHistory(drawn) ? entries.filter((e) => steps(e, machines)) : entries;
    return {
      ...rowOf(entries.at(-1)!),
      // a newer entry that stayed where it was is no step, so it says nothing of where the thing came from
      from: (kept.at(-1) ?? entries.at(-1)!).from,
      steps: kept.length,
      trail: kept.map(({ to, event, occurredOn }) => ({ state: to!, event, at: occurredOn })),
    };
  });
  if ((!machine || machine === "board") && !byMachine.has("board"))
    rows.push({ machine: "board", id, task: id, title: id, model: "", trail: [] } as unknown as GqlRow);
  return rows;
}
