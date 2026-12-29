// The Star Map's reads: the list and detail reads the page arranges into its Board, and the machine and task rows its
// In Progress level is worked out from. The page counts the rows and works out the steps itself (`render/sky.ts`).
import type { BoardLevel, BoardReadV1, ProgressLayout, ProgressModel, RawTask, ReviewLevel, TaskListedV1 } from ".";
import { KANBAN_READS, kanbanReads, tasksUrl, traceRows } from "./kanbanReads";
import { midnight } from "../render/sky";
import type { GqlRow, Read } from "./pageStream";
import {
  UNFINISHED,
  finishedIn,
  listed,
  listedRows,
  milestoneKeys,
  milestoneList,
  need,
  one,
  settledOfV1,
  type Ask,
} from "./v1";
import { upper } from "../shared/upper";

/** How many rows each machine holds, a read the Star Map alone makes. */
const ROW_COUNTS = "/api/v1/machineRowCounts";

/** The whole rows of `machines`, over all their pages, as the page holds a row; throws when a page is refused. */
export async function wholeRows(ask: Ask, machines: readonly string[]): Promise<GqlRow[]> {
  const filter = machines.map((name) => `machine = "${name}"`).join(" OR ");
  return (await listedRows(ask, one(KANBAN_READS.rows, "-"), filter)).items;
}

/** How many runs of no Task each machine holds, the rows the first read leaves out; throws when the read is refused. */
export async function runTotals(ask: Ask): Promise<Record<string, number>> {
  const url = `${ROW_COUNTS}?pageSize=500`;
  const { items } = await listed<{ machine: string; runs: number }>(ask, url, "counts");
  const totals: Record<string, number> = {};
  for (const { machine, runs } of items) totals[machine] = (totals[machine] ?? 0) + runs;
  return totals;
}

type Machines = ReturnType<typeof kanbanReads>;

/** How many of `archived` the map counts as archived today: a Done Task takes an archive time too when it leaves the Board,
 *  and is not the Archived lane's. */
function archivedToday(
  archived: readonly { state: string; archivedOn?: number | null }[],
  roles: BoardReadV1["roles"],
) {
  const today = midnight();
  return archived.filter((t) => t.state === roles.final && t.state !== roles.done && (t.archivedOn ?? 0) >= today)
    .length;
}

/**
 * The Board as the Star Map draws it; throws when a read is refused. `read` is its first picture: the open Tasks, their
 * machine rows, every machine and the Board, which index.html's head asks by the same URLs. `later`, called once that
 * picture is handed over, adds the Tasks finished and archived since `since`, then calls `jobs()` and reads the milestones,
 * so the jobs are asked between the two.
 */
export async function starRead(
  ask: Ask,
  machines: Machines,
): Promise<{ read: Read; later: (since: string, jobs: () => void) => Promise<Read> }> {
  const tasksOf = (filter: string) => listed<TaskListedV1>(ask, tasksUrl(KANBAN_READS.tasks, [filter]), "tasks");
  const [open, rows, , board] = await Promise.all([
    tasksOf(UNFINISHED),
    // every machine's rows of the open Tasks at once (AIP-159): a level reads its machines' whole rows
    listedRows(ask, one(KANBAN_READS.rows, "-"), "open=true"),
    machines.every(),
    need<BoardReadV1>(ask, KANBAN_READS.board),
  ]);
  const geometry = machines.record("board")?.geometry as
    { levels?: BoardLevel[]; review?: ReviewLevel | null } | undefined;
  // without its machine the page would draw no task and call the Board live
  if (!geometry) throw new Error("no answer: the board's machine");

  /** The Board over the open Tasks and `finished`, `archived` being those the archive read named. */
  const boardOf = (position: number, finished: TaskListedV1[], archived: TaskListedV1[]): Read => ({
    tasks: {
      position,
      // a done Task no one archived is still on the Board, as a card; an archived one only settles by the sun
      items: [...open.items, ...finished.filter((t) => !t.archivedOn)].map(machines.cardOf),
      settled: finished.filter((t) => t.archivedOn).map((t) => settledOfV1(t, t.completedOn)),
      milestoneDone: [],
      archivedToday: archivedToday(archived, board.roles),
      machineTasks: rows.items,
    },
    board: {
      taskPrefix: board.taskPrefix,
      roles: board.roles,
      machines: machines.machines(),
      layout: geometry.levels ?? [],
      review: geometry.review ?? null,
    },
  });

  async function later(since: string, jobs: () => void) {
    const reads = Promise.all([tasksOf(`completedOn >= "${since}"`), tasksOf(`archivedOn >= "${since}"`)]);
    jobs();
    // a task names its milestone by UUID alone, so the cards' keys come from the milestones
    const keyed = milestoneList(ask);
    const [completed, archived] = await reads;
    const listedKeys = new Set(open.items.map((t) => t.key));
    const named = finishedIn([...completed.items, ...archived.items], listedKeys, board.roles.done);
    const finished = [...new Map(named.map((t) => [t.key, t])).values()];
    await milestoneKeys(ask, [...open.items, ...finished], keyed);
    // the oldest of the reads: a change one of them lacks is replayed, and one it holds folds to nothing
    const position = Math.min(open.position, rows.position, completed.position, archived.position);
    return boardOf(position, finished, archived.items);
  }

  return { read: boardOf(Math.min(open.position, rows.position), [], []), later };
}

/** The declaration a lens round's machine carries: the event that opens a round, each lens's start event and each lens event's label. */
interface Round {
  round: string;
  starts: Record<string, string>;
  labels: Record<string, string>;
}
interface State {
  id: string;
  initial?: boolean;
  final?: boolean;
}
type Step = { state: string; event: string };

/** A qa state that waits on a lens after an earlier one objected or timed out, named for that lens with a suffix. */
const WAIT = /_(dirty|failed)$/;

/** Each lens's state in a row's last round: the label of the event a step recorded for the lens its row stood at, else running once the lens's start event is recorded, else queued. */
export function lensStates(trail: readonly Step[], lenses: readonly string[], qa: Round): Record<string, string> {
  const last = trail.findLastIndex((s) => s.event === qa.round);
  const states: Record<string, string> = Object.fromEntries(lenses.map((lens) => [lens, "queued"]));
  if (last < 0) return states;
  for (let i = last + 1; i < trail.length; i++) {
    const before = trail[i - 1]!,
      step = trail[i]!,
      running = qa.starts[step.event];
    if (running && upper(states[running]) === "QUEUED") states[running] = "running";
    const lens = before.state.replace(WAIT, ""); // the lens a verdict is for is the one the round stood at
    if (step.event in qa.labels && lens in states) states[lens] = qa.labels[step.event]!;
  }
  return states;
}

/** The round and lens states of each Task in qa, by its id, as its rows read brought them. */
export type Rounds = Map<string, Promise<{ round: number; lenses: Record<string, string> }>>;

/**
 * The In Progress level of the Board: the phase machine's `geometry`, and each working Task of `cards` with its phase and, in
 * qa, its round and lens states, counted from its own rows read, one a Task `rounds` does not hold. Empty when the Board declares no phase machine.
 */
export async function progressRead(
  ask: Ask,
  machines: Machines,
  cards: Iterable<RawTask>,
  working: string | null | undefined,
  rounds: Rounds = new Map(),
): Promise<ProgressModel> {
  const phase = machines
    .machines()
    .find(
      (m) =>
        m.name !== "board" && (machines.record(m.name)?.geometry as { levels?: unknown[] } | undefined)?.levels?.length,
    );
  const record = phase && machines.record(phase.name);
  if (!record || !working) return { layout: [], lenses: [], tasks: [] };
  const layout = (record.geometry as { levels: ProgressLayout[] }).levels;
  const states = (record.states as unknown as State[]).filter((s) => !s.final);
  const ids = new Set(states.map((s) => s.id)),
    first = (states.find((s) => s.initial) ?? states[0])?.id ?? "";
  const link = record.children.find((c) => (machines.record(c.machine)?.starMap as Round | undefined)?.round);
  const qa = link && {
    phase: link.state,
    machine: link.machine,
    round: "",
    starts: {},
    labels: {},
    ...(machines.record(link.machine)!.starMap as unknown as Partial<Round>),
  };
  const lenses = qa
    ? (machines.record(qa.machine)!.states as unknown as State[])
        .filter((s) => !s.final && !WAIT.test(s.id))
        .map((s) => s.id)
    : [];
  const tasks = await Promise.all(
    [...cards]
      .filter((c) => c.state === working)
      .map(async (card) => {
        const stored = card.stored?.phase as string | null | undefined;
        // an unknown phase orbits the entry, as on the Board
        const at = stored && ids.has(stored) ? stored : first;
        const held = {
          id: card.id,
          phase: at,
          round: null as number | null,
          lenses: null as Record<string, string> | null,
        };
        if (!qa || at !== qa.phase) return held;
        let counted = rounds.get(card.id);
        if (!counted)
          rounds.set(
            card.id,
            (counted = traceRows(ask, card.id).then((rows) => {
              const trail = rows.find((r) => r.machine === qa.machine)?.trail ?? [];
              return {
                round: Math.max(trail.filter((s) => s.event === qa.round).length, 1),
                lenses: lensStates(trail, lenses, qa),
              };
            })),
          );
        return { ...held, ...(await counted) };
      }),
  );
  return { layout, lenses, tasks } as ProgressModel;
}
