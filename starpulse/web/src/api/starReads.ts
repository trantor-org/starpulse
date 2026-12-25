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
  TaskSummaryPage,
} from ".";
import { KANBAN_READS, type kanbanReads } from "./kanbanReads";
import { midnight } from "../render/sky";
import type { GqlRow, GqlSettled, Read } from "./stream";
import { taskOfSummary } from "./taskChange";
import { PAGE_SIZE, listed, need, one, type Ask } from "./v1";

/** The Star Map's Board and Task reads, and the stream it follows them with. */
export const STAR_READS = {
  board: "/api/board",
  tasks: "/api/tasks",
  taskRows: "/api/tasks/{id}/rows",
  rows: "/api/v1/machines/{name}/rows",
  rowCounts: "/api/v1/machineRowCounts",
  stream: "/api/stream",
} as const;

/** The most rows a page of the v1 rows read holds. */
const ROWS_PAGE = 500;

/** The whole rows of `machines`, over all their pages, as the page holds a row; throws when a page is refused. */
export async function wholeRows(ask: Ask, machines: readonly string[]): Promise<GqlRow[]> {
  const filter = machines.map((name) => `machine = "${name}"`).join(" OR ");
  const url = `${one(STAR_READS.rows, "-")}?pageSize=${ROWS_PAGE}&filter=${encodeURIComponent(filter)}`;
  const { items } = await listed<GqlRow>(ask, url, "rows");
  // v1 names a Task by UUID: the page names it by key, which is the row's id
  return items.map((row) => ({ ...row, task: row.id }));
}

/** How many rows each machine holds, those of done Tasks and runs too; throws when the read is refused. */
export async function rowTotals(ask: Ask): Promise<Record<string, number>> {
  const url = `${STAR_READS.rowCounts}?pageSize=${ROWS_PAGE}`;
  const { items } = await listed<{ machine: string; count: number }>(ask, url, "counts");
  const totals: Record<string, number> = {};
  for (const { machine, count } of items) totals[machine] = (totals[machine] ?? 0) + count;
  return totals;
}

/** Every Task a list read keeps, over all its pages, and the stream position its first page was read at. */
async function every(ask: Ask, path: string, query = "") {
  const url = `${path}?${query}limit=${PAGE_SIZE}`;
  const first = await need<TaskSummaryPage>(ask, url);
  const items = [...first.items];
  for (let next = first.next; next;) {
    const page = await need<TaskSummaryPage>(ask, `${url}&cursor=${encodeURIComponent(next)}`);
    items.push(...page.items);
    next = page.next;
  }
  return { position: first.position, items };
}

/** A task's rows on every machine, each with its whole trail, which a hover or a click on it draws. */
export const traceUrl = (task: string) => one(STAR_READS.taskRows, task);

type Machines = ReturnType<typeof kanbanReads>;

/** The Board as the Star Map draws it, reading the finished and archived Tasks since `since`; throws when a read is refused. */
export async function starRead(ask: Ask, machines: Machines, since: string): Promise<Read> {
  const [board, open, completed, archived, rows] = await Promise.all([
    need<BoardRead>(ask, STAR_READS.board),
    every(ask, STAR_READS.tasks),
    every(ask, STAR_READS.tasks, `completeTime=${since}&`),
    every(ask, STAR_READS.tasks, `archiveTime=${since}&`),
    // every machine's rows of the open Tasks at once (AIP-159): a level reads its machines' whole rows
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
