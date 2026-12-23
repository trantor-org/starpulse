// The Star Map's reads: the list and detail reads the page arranges into its Board, and the machine and task rows its
// In Progress level is worked out from. The page counts the rows and works out the steps itself (`render/sky.ts`).
import type {
  BoardRead,
  MachineRowPage,
  MachineTaskPage,
  ProgressLayout,
  ProgressModel,
  RawTask,
  ReviewLevel,
  BoardLevel,
  TaskSummary,
} from ".";
import { KANBAN_READS, every, need, one, type Ask, type kanbanReads } from "./kanbanReads";
import { midnight } from "../render/sky";
import type { GqlRow, GqlSettled, Read } from "./stream";
import { taskOfSummary } from "./taskChange";

/** A task's rows on every machine, each with its whole trail, which a hover or a click on it draws. */
export const traceUrl = (task: string) => one(KANBAN_READS.taskRows, task);

type Machines = ReturnType<typeof kanbanReads>;

/** The Board as the Star Map draws it, reading the finished and archived Tasks since `since`; throws when a read is refused. */
export async function starRead(ask: Ask, machines: Machines, since: string): Promise<Read> {
  const [board, open, completed, archived, rows] = await Promise.all([
    need<BoardRead>(ask, KANBAN_READS.board),
    every(ask, KANBAN_READS.tasks),
    every(ask, KANBAN_READS.tasks, `completeTime=${since}&`),
    every(ask, KANBAN_READS.tasks, `archiveTime=${since}&`),
    // every machine's rows of the open Tasks at once (AIP-159): a level or a search reads a machine's whole rows
    need<MachineRowPage>(ask, `${one(KANBAN_READS.rows, "-")}?open=true`),
    machines.every(),
  ]);
  const geometry = machines.record("board")?.geometry as
    { levels?: BoardLevel[]; review?: ReviewLevel | null } | undefined;
  // without its machine the page would draw no task and call the Board live
  if (!geometry) throw new Error("no answer: the board's machine");
  const listed = new Set(open.items.map((t) => t.id));
  const gone = new Map(
    [...completed.items, ...archived.items]
      .filter((t) => !listed.has(t.id) && t.state === board.roles.done)
      .map((t) => [t.id, t]),
  );
  const settled: GqlSettled[] = [...gone.values()].map(
    ({ id, state, completeTime, title, model, effort, milestone, labels }) => ({
      id,
      state,
      at: completeTime ?? null,
      created: null,
      title,
      model: model ?? null,
      effort: effort ?? null,
      milestone: milestone ?? "",
      labels,
    }),
  );
  const today = midnight();
  return {
    tasks: {
      // the oldest of the reads: a change one of them lacks is replayed, and one it holds folds to nothing
      position: Math.min(open.position, completed.position, archived.position, rows.position),
      items: open.items.map(taskOfSummary),
      settled,
      milestoneDone: [],
      // Done Tasks take an archive time too when they leave the board: they are not the Archived lane's
      archivedToday: archived.items.filter(
        (t: TaskSummary) =>
          t.state === board.roles.final && t.state !== board.roles.done && (t.archiveTime ?? 0) >= today,
      ).length,
      machineTasks: rows.items as unknown as GqlRow[],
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
 * The In Progress level of the Board: the phase machine's `geometry`, and each working Task of `cards` with its phase, side
 * machine and, in qa, its round and lens states, counted from its own rows read, one a Task `rounds` does not hold. Empty when the Board declares no phase machine.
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
  const branches = new Set(layout[0]?.branches.map((b) => b.machine));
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
        const stored = (card.stored ?? {}) as { phase?: string | null; substate?: string | null };
        // an unknown phase orbits the entry, as on the Board
        const at = stored.phase && ids.has(stored.phase) ? stored.phase : first;
        // the machine the Task runs: a side machine is a branch
        const running = card.skill?.name,
          branch = running && branches.has(running) ? running : null;
        const held = {
          id: card.id,
          phase: at,
          branch,
          station: branch ? (stored.substate ?? null) : null,
          round: null as number | null,
          lenses: null as Record<string, string> | null,
        };
        if (!qa || at !== qa.phase) return held;
        let counted = rounds.get(card.id);
        if (!counted)
          rounds.set(
            card.id,
            (counted = need<MachineTaskPage>(ask, traceUrl(card.id)).then(({ items }) => {
              const trail = items.find((r) => r.machine === qa.machine)?.trail ?? [];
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
