// The Star Map's reads: the list and detail reads the page arranges into its Board, and the machine and task rows its
// In Progress level is worked out from. The page counts the rows and works out the steps itself (`render/sky.ts`).
import type {
  BoardLevel,
  BoardReadV1,
  ProgressLayout,
  ProgressModel,
  RawTask,
  ReviewLevel,
  StarMapV1,
  TaskListedV1,
} from ".";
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
function archivedToday(archived: readonly { state: string; archivedOn?: number | null }[], roles: StarMapV1["roles"]) {
  const today = midnight();
  return archived.filter((t) => t.state === roles.final && t.state !== roles.done && (t.archivedOn ?? 0) >= today)
    .length;
}

/** The read the map's first draw waits on, for a canvas the shape of this window less the navigator (`--nav`), as index.html's head asks it. */
export function starMapUrl(): string {
  return `/api/v1/starMap?shape=${((globalThis.innerWidth - 250) / globalThis.innerHeight).toFixed(3)}`;
}

/**
 * The map as its first draw shows it, from the one read at `url`; throws when it is refused. No Task has a name, label,
 * dependency or pull request: `starRead` brings those once the map is drawn.
 */
export async function starMapRead(ask: Ask, url: string): Promise<Read> {
  const map = await need<StarMapV1>(ask, url);
  const machines = kanbanReads(ask);
  map.machines.forEach(machines.hold);
  const geometry = machines.record("board")?.geometry as
    { levels?: BoardLevel[]; review?: ReviewLevel | null } | undefined;
  if (!geometry) throw new Error("no answer: the board's machine");
  const { done } = map.roles,
    since = Date.now() / 1000 - 86_400;
  // the order `starRead` then holds them in, which the map places its dots by: the day's completed by key, then the rest
  const gone = map.archivedTasks.filter((t) => t.state === done),
    completed = (t: (typeof gone)[number]) => (t.completedOn ?? 0) >= since;
  return {
    tasks: {
      position: map.position,
      items: map.tasks.map((t) => ({
        id: t.key,
        title: "",
        state: t.state,
        model: t.model,
        effort: null,
        created: t.createdOn,
        entered: t.enteredOn,
        frozen: t.frozen,
        assignee: "",
        labels: [],
        dependencies: [],
        prs: [],
      })),
      settled: [
        ...gone.filter(completed).toSorted((a, b) => (a.key < b.key ? -1 : 1)),
        ...gone.filter((t) => !completed(t)),
      ].map((t) => ({
        id: t.key,
        state: t.state,
        at: t.completedOn,
        created: t.createdOn,
        title: "",
        model: t.model,
        effort: null,
        milestone: "",
        labels: [],
      })),
      milestoneDone: [],
      archivedToday: archivedToday(map.archivedTasks, map.roles),
      machineTasks: map.rows.map((r) => ({
        machine: r.machine,
        id: r.key,
        task: r.key,
        title: r.taskId ? "" : r.key,
        model: "",
        state: r.state,
        steps: r.steps,
        active: r.activeOn,
      })),
    },
    board: {
      taskPrefix: map.taskPrefix,
      roles: map.roles,
      machines: machines.machines(),
      layout: geometry.levels ?? [],
      review: geometry.review ?? null,
    },
  };
}

/** The Board as the Star Map draws it, reading the finished and archived Tasks since `since`; throws when a read is refused. */
export async function starRead(ask: Ask, machines: Machines, since: string): Promise<Read> {
  // a task names its milestone by UUID alone, so the cards wait on the milestones' keys
  const keyed = milestoneList(ask);
  const tasksOf = (filter?: string) => listed<TaskListedV1>(ask, tasksUrl(KANBAN_READS.tasks, [filter]), "tasks");
  const [board, open, completed, archived, rows] = await Promise.all([
    need<BoardReadV1>(ask, KANBAN_READS.board),
    tasksOf(UNFINISHED),
    tasksOf(`completedOn >= "${since}"`),
    tasksOf(`archivedOn >= "${since}"`),
    // every machine's rows of the open Tasks at once (AIP-159): a level reads its machines' whole rows
    listedRows(ask, one(KANBAN_READS.rows, "-"), "open=true"),
    machines.every(),
  ]);
  const geometry = machines.record("board")?.geometry as
    { levels?: BoardLevel[]; review?: ReviewLevel | null } | undefined;
  // without its machine the page would draw no task and call the Board live
  if (!geometry) throw new Error("no answer: the board's machine");
  const listedKeys = new Set(open.items.map((t) => t.key));
  const named = finishedIn([...completed.items, ...archived.items], listedKeys, board.roles.done);
  const finished = [...new Map(named.map((t) => [t.key, t])).values()];
  await milestoneKeys(ask, [...open.items, ...finished], keyed);
  // a done Task no one archived is still on the Board, as a card; an archived one only settles by the sun
  const onBoard = finished.filter((t) => !t.archivedOn);
  const settled = finished.filter((t) => t.archivedOn).map((t) => settledOfV1(t, t.completedOn));
  return {
    tasks: {
      // the oldest of the reads: a change one of them lacks is replayed, and one it holds folds to nothing
      position: Math.min(open.position, completed.position, archived.position, rows.position),
      items: [...open.items, ...onBoard].map(machines.cardOf),
      settled,
      milestoneDone: [],
      archivedToday: archivedToday(archived.items, board.roles),
      machineTasks: rows.items,
    },
    board: {
      taskPrefix: board.taskPrefix,
      roles: board.roles,
      machines: machines.machines(),
      layout: geometry.levels ?? [],
      review: geometry.review ?? null,
    },
  };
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

/** Each lens's state in a row's last round: the label of the event a step recorded for the lens its row stood at, else running once the lens's start event is recorded, else queued. */
export function lensStates(trail: readonly Step[], lenses: readonly string[], qa: Round): Record<string, string> {
  const last = trail.findLastIndex((s) => s.event === qa.round);
  const states: Record<string, string> = Object.fromEntries(lenses.map((lens) => [lens, "queued"]));
  if (last < 0) return states;
  for (let i = last + 1; i < trail.length; i++) {
    const before = trail[i - 1]!,
      step = trail[i]!,
      running = qa.starts[step.event];
    if (running && states[running] === "queued") states[running] = "running";
    const lens = before.state.replace(/_dirty$/, ""); // the lens a verdict is for is the one the round stood at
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
        .filter((s) => !s.final && !s.id.endsWith("_dirty"))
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
