// The Kanban's reads: the lists its first cards draw from, then the list and detail reads the page arranges into its
// stacks, holds, outline and status lines behind them, and the reads a change of the Tasks stream calls for.
import type {
  BoardReadV1,
  GraphMachine,
  MachineDrawing,
  MachineRecord,
  MachinesV1,
  MilestoneV1,
  OutlineRow,
  SessionV1,
  TaskChangeV1,
  TaskKindListV1,
  TaskListedV1,
} from ".";
import type { GqlRow, GqlSettled, GqlTask, Read } from "./pageStream";
import type { PageChange } from "./taskChange";
import { keptSince, loadKeeps } from "../shared/boardKeep";
import {
  PAGE_SIZE,
  cardOfV1,
  listed,
  listedRelations,
  listedRows,
  milestoneKey,
  milestoneKeys,
  milestoneList,
  milestonesUrl,
  need,
  one,
  readMilestoneKeys,
  rowOfV1,
  settledOfV1,
  type Ask,
  type CardTask,
  type RowV1,
  UNFINISHED,
  UNMET,
  RELATIONS_PATH,
  waitsOf,
} from "./v1";
import { upper } from "../shared/upper";

/** The paths the Kanban reads, each as the OpenAPI document names it (`src/tests/templateReads.test.ts`). */
export const KANBAN_READS = {
  board: "/api/v1/board",
  health: "/api/v1/health",
  tasks: "/api/v1/tasks",
  task: "/api/v1/tasks/{id}",
  taskRows: "/api/v1/tasks/{id}/rows",
  transitions: "/api/v1/machines/{name}/transitions",
  taskRecord: "/api/v1/tasks/{id}/record",
  spend: "/api/v1/spend",
  taskComments: "/api/v1/tasks/{id}/comments",
  relations: RELATIONS_PATH,
  milestones: "/api/v1/milestones",
  machines: "/api/v1/machines",
  machine: "/api/v1/machines/{name}",
  drawing: "/api/v1/machines/{name}/drawing",
  rows: "/api/v1/machines/{name}/rows",
  sessions: "/api/v1/sessions",
  accounts: "/api/v1/accounts",
  stream: "/api/v1/stream",
  kinds: "/api/v1/taskKinds",
} as const;

/** How far back the finished and archived Tasks are read, in seconds: the Done column's and the header's day. */
const DAY = 86_400;
/** The status-line machines of a board whose config declares no Kanban View. */
const STATUS_MACHINES = ["harness", "ci"];
/** The most Tasks one rows read names: a request line holds only so many. */
const NAMED = 100;

/** The instant the day's finished and archived Tasks are read from, at `now` seconds. */
export const dayBefore = (now: number) => new Date((now - DAY) * 1000).toISOString();

/** The instant the oldest Done card a view keeps finished at, by the Admin's `settings`; `since` when none is kept longer. */
function keptFrom(since: string, settings: unknown) {
  const { board, timezone } = (settings ?? {}) as { board?: unknown; timezone?: unknown };
  const { starmap, kanban, timezone: zone } = loadKeeps(board, timezone);
  const now = Date.now() / 1000;
  const from = Math.min(keptSince(starmap, now, zone), keptSince(kanban, now, zone)) * 1000;
  return from < Date.parse(since) ? new Date(from).toISOString() : since;
}

/** The task list at `path` that keeps what every one of `filters` does. */
export function tasksUrl(path: string, filters: (string | null | undefined)[]) {
  const filter = filters.filter(Boolean).join(" AND ");
  return `${path}?pageSize=${PAGE_SIZE}${filter ? `&filter=${encodeURIComponent(filter)}` : ""}`;
}

/** A task's rows on every machine (`machine`: that one's alone), each with its whole trail; throws when a page is refused. */
export async function traceRows(ask: Ask, task: string, machine?: string): Promise<GqlRow[]> {
  const url = tasksUrl(one(KANBAN_READS.taskRows, task), [machine && `machine=${machine}`]);
  const { items } = await listed<RowV1>(ask, url, "rows");
  return items.map(rowOfV1) as GqlRow[];
}

/** A state's name as the server titles it:its label, else its id with spaces, every word capitalised. */
function titled(id: string, label?: string) {
  const spaced = id.replace(/_/g, " ");
  const name = label ?? spaced.charAt(0).toUpperCase() + spaced.slice(1).toLowerCase();
  return name
    .split(" ")
    .map((word) => word.charAt(0).toUpperCase() + word.slice(1))
    .join(" ");
}

/** The rows of a record, which the schema leaves open. */
interface Rows {
  states: {
    id: string;
    label?: string;
    initial?: boolean;
    final?: boolean;
    role?: string | null;
    priority?: number;
    hidden?: boolean;
    skill?: string;
  }[];
  transitions: { event: string; from: string | string[]; to: string }[];
  writers?: { event: string; actor: string }[];
  launches?: { name: string; skill: string; machine?: string | null }[];
}

/** A machine's record as the page draws a machine. */
export function machineOf(record: MachineRecord): GraphMachine {
  const { name, source, children, layout } = record;
  const { states, transitions, writers = [], launches = [] } = record as unknown as Rows;
  const rests = new Set((layout?.rests ?? []) as string[]);
  const order = states.map((s) => s.id);
  const written: Record<string, object[]> = {};
  for (const { event, ...writer } of writers) (written[event] ??= []).push(writer);
  return {
    name,
    ...(source ? { source } : {}),
    ...((record.starMap as { round?: string } | null)?.round ? { lenses: true } : {}),
    states: states.map((s) => ({
      id: s.id,
      name: titled(s.id, s.label),
      initial: !!s.initial,
      final: !!s.final || rests.has(s.id),
      priority: s.priority ?? 0,
      role: rests.has(s.id) ? "final" : s.initial ? "initial" : (s.role ?? (s.final ? "final" : null)),
      ...(s.hidden ? { hidden: true } : {}),
      ...(s.skill ? { skill: s.skill } : {}),
    })),
    // by source state, the order the Star Map lays them out in: a record lists them by event
    transitions: transitions
      .flatMap(({ event, from, to }) => [from].flat().map((at) => ({ source: at, target: to, event })))
      .sort((a, b) => order.indexOf(a.source) - order.indexOf(b.source)),
    submachines: children.map(({ machine, state, exits = {}, routes = {}, when = "", skill = "" }) => ({
      machine,
      state,
      exits,
      routes,
      when,
      skill,
      parent: name,
    })),
    writers: written,
    launches: Object.fromEntries(launches.map(({ name: dag, ...launch }) => [dag, { machine: null, ...launch }])),
  } as unknown as GraphMachine;
}

/** What fills in behind the first cards. */
type Later = Pick<Read, "milestones" | "sessions" | "kindPaths" | "timeBudgets"> & {
  rows: GqlRow[];
  cards: GqlTask[];
  settled: GqlSettled[];
};

/** One connection's Kanban reads over `ask`, holding the machines it has read. */
export function kanbanReads(ask: Ask) {
  const records = new Map<string, MachineRecord>(),
    drawn = new Map<string, GraphMachine>();
  const asked = new Map<string, Promise<void>>();
  let status: string[] = STATUS_MACHINES;
  /** `machines` as last built; a record read since voids it. */
  let built: GraphMachine[] | null = null;
  /** Each Task's key by the UUID a change of the stream names it by. */
  const tasks = new Map<string, string>();
  const cardOf = (task: CardTask) => (tasks.set(task.id, task.key), cardOfV1(task));

  const hold = (found: MachineRecord) => {
    records.set(found.name, found);
    drawn.set(found.name, machineOf(found));
    built = null;
  };

  const record = (name: string) => {
    let read = asked.get(name);
    if (!read) {
      read = ask<MachineRecord>(one(KANBAN_READS.machine, name)).then(
        (found) => {
          if (found) hold(found);
        },
        () => void asked.delete(name), // asked again by the next change that names it
      );
      asked.set(name, read);
    }
    return read;
  };

  const drawings = new Map<string, Promise<MachineDrawing>>();
  /** Where the page places the machine `name`, read once a connection; throws when refused. */
  const drawing = (name: string) => {
    let read = drawings.get(name);
    if (!read) drawings.set(name, (read = need<MachineDrawing>(ask, one(KANBAN_READS.drawing, name))));
    return read;
  };

  /** Reads each machine of `names` not yet read, then each one it hangs off. */
  async function load(names: (string | null | undefined)[]): Promise<void> {
    const wanted = [...new Set(names)].filter((n): n is string => !!n);
    await Promise.all(wanted.map(record));
    const above = wanted
      .flatMap((n) => records.get(n)?.parents.map((p) => p.machine) ?? [])
      .filter((n) => !asked.has(n));
    if (above.length) await load(above);
  }

  /** The machines read, each with the links a child's record names that its own omits (the CI machine's, which the server attaches), the Board's with the workflows that write to any. */
  function machines(): GraphMachine[] {
    if (built) return built;
    // the Board's first, then by name, whichever read answered first; a plain compare, as `localeCompare` builds a collator on its first call
    const names = [...drawn.keys()].sort(
      (a, b) => Number(b === "board") - Number(a === "board") || (a < b ? -1 : a > b ? 1 : 0),
    );
    const held = new Map(names.map((name) => [name, drawn.get(name)!]));
    for (const name of names) {
      const { parents } = records.get(name)!;
      for (const { machine: parent, state, when = "", skill = "", exits = {}, routes = {} } of parents) {
        const above = held.get(parent);
        if (!above || !state || above.submachines!.some((l) => l.machine === name && l.state === state)) continue;
        held.set(parent, {
          ...above,
          submachines: [...above.submachines!, { machine: name, state, when, skill, exits, routes, parent }],
        });
      }
    }
    const actors = new Set(
      [...held.values()].flatMap((m) =>
        Object.values(m.writers ?? {})
          .flat()
          .map((w) => w.actor),
      ),
    );
    const board = held.get("board");
    if (board) held.set("board", { ...board, dagActors: [...actors].filter((a) => a.includes("/")).sort() });
    return (built = [...held.values()]);
  }

  /**
   * The `done` and `total` of each milestone a Task not Done names, read by key; undefined when the read failed.
   */
  async function milestones(
    cards: Iterable<{ state: string; milestone?: string | null }>,
    done: string | null | undefined,
  ): Promise<OutlineRow[] | undefined> {
    const ids = [...new Set([...cards].flatMap((c) => (c.state !== done && c.milestone ? [c.milestone] : [])))].sort();
    if (!ids.length) return [];
    // a read by key names a closed or archived milestone too
    const found = (await listed<MilestoneV1>(ask, milestonesUrl(ids), "milestones").catch(() => undefined))?.items;
    return found?.map((m) => ({ milestone: m.key, done: m.done ?? 0, total: m.total ?? 0 }));
  }

  /**
   * The rows of `read` a phase track climbs, those of no status machine, with their machines read. None carries a trail or
   * draws a status line: those come from the status machines alone.
   */
  async function phaseRows(read: GqlRow[]): Promise<GqlRow[]> {
    const held = read.filter((r) => r.machine !== "board" && !status.includes(r.machine) && (r.steps ?? 0) > 0);
    await load([drawn.get("board")?.submachines?.[0]?.machine, ...held.map((r) => r.machine)]);
    return held.map((r) => ({ ...r, trail: [], phaseOnly: true }));
  }

  /** Reads every machine's definition in one list, following its pages. */
  async function everyMachine(): Promise<void> {
    // the server's largest page of definitions
    const url = `${KANBAN_READS.machines}?view=FULL&pageSize=25`;
    let token = "";
    do {
      const next = token ? `&pageToken=${encodeURIComponent(token)}` : "";
      const page = await need<MachinesV1>(ask, url + next);
      // a list asked without `archived` holds definitions alone, no retired machine's row
      for (const found of (page.machines ?? []) as MachineRecord[]) {
        hold(found);
        asked.set(found.name, Promise.resolve());
      }
      token = page.nextPageToken ?? "";
    } while (token);
  }

  /** The status machines' rows of the Tasks `ids`, read by name. */
  async function named(ids: string[]): Promise<GqlRow[]> {
    // a request line holds only so many ids
    const filters = Array.from({ length: Math.ceil(ids.length / NAMED) }, (_, i) =>
      ids
        .slice(i * NAMED, (i + 1) * NAMED)
        .map((id) => `taskId=${id}`)
        .join(" OR "),
    );
    const reads = await Promise.all(
      status
        .filter((n) => drawn.has(n))
        .flatMap((name) => filters.map((filter) => listedRows(ask, one(KANBAN_READS.rows, name), filter))),
    );
    return reads.flatMap((read) => read.items);
  }

  /**
   * The status machines' rows of the Tasks `ids` that have one, and the phase rows of the Tasks of `working`, from
   * `every` open Task's rows. That read leaves out a Done Task, so those of `done` have theirs read by name. A refused
   * read drops the connection, rather than leave the status lines blank.
   */
  async function rows(every: GqlRow[], ids: Set<string>, working: Set<string>, done: string[]): Promise<GqlRow[]> {
    const finished = await named(done);
    const found = [...every.filter((r) => status.includes(r.machine) && ids.has(r.id)), ...finished].filter(
      (r) => (r.steps ?? 0) > 0,
    );
    return [...found.map((r) => ({ ...r, trail: [] })), ...(await phaseRows(every.filter((r) => working.has(r.id))))];
  }

  /**
   * The Board as the Kanban first draws it, its open Tasks alone: the open Tasks, their unmet relations, the Board, its
   * machine and the open milestones, which index.html's head asks by the same URLs. It throws when one but the
   * milestones is refused. `later`, called once those cards show, adds the Tasks finished in the last day and the Done
   * cards a view keeps past it, the board's submachines and the phases' machines and rows, the status lines, the
   * harness sessions, the milestones' counts and the task kinds, which fill in behind them.
   */
  async function first(
    now: () => number,
    settings: () => Promise<unknown> | null = () => null,
  ): Promise<{ read: Read; later: () => Promise<Later> }> {
    const tasksOf = (path: string, filters: (string | null | undefined)[]) =>
      listed<TaskListedV1>(ask, tasksUrl(path, filters), "tasks");
    const everyOpen = tasksOf(KANBAN_READS.tasks, [UNFINISHED]),
      held = need<BoardReadV1>(ask, KANBAN_READS.board),
      machine = need<MachineRecord>(ask, one(KANBAN_READS.machine, "board")),
      related = listedRelations(ask, UNMET),
      keyed = milestoneList(ask);
    // each is awaited below; one refused ahead of its turn is not unheard
    for (const read of [everyOpen, related, held, machine]) read.catch(() => {});
    const { taskPrefix, roles, phaseMachine, views } = await held,
      view = views.kanban,
      path = view?.list.path ?? KANBAN_READS.tasks,
      kept = view?.list.filter;
    status = view?.machines ?? STATUS_MACHINES;
    // the head cannot know a View's own list, so a board that declares one has it read behind the whole one
    const open = await (kept || path !== KANBAN_READS.tasks ? tasksOf(path, [kept, UNFINISHED]) : everyOpen);
    const relations = await related;
    // without its machine the page would draw no card and call the Board live
    hold(await machine);
    // a refused milestone read leaves its name off the cards until `later` asks again
    await milestoneKeys(ask, open.items, keyed).catch(() => {});
    // the task list names no links: the relations hold them
    const waits = waitsOf(relations.items);
    const cardsOf = (items: TaskListedV1[]) => items.map((t) => cardOf({ ...t, dependencies: waits.get(t.key) ?? [] }));

    /** The Tasks finished in the last day, and the Done ones a view keeps longer. */
    async function finished() {
      const keeps = await settings();
      // taken after the first read, so the two overlap rather than leave a gap
      const since = dayBefore(now());
      const { items } = await tasksOf(path, [kept, `completedOn >= "${keeps ? keptFrom(since, keeps) : since}"`]);
      const done = items.filter((t) => t.state === roles.done);
      return {
        // a Done Task no one archived is still on the Board, as a card
        cards: done.filter((t) => !t.archivedOn),
        gone: done.filter((t) => t.archivedOn && (t.completedOn ?? 0) >= Date.parse(since) / 1000),
      };
    }

    async function later(): Promise<Later> {
      const day = finished(),
        definitions = everyMachine(),
        openRows = listedRows(ask, one(KANBAN_READS.rows, "-"), "open=true");
      // a Task that finished between the two reads is drawn as the later one answers it
      const all = day.then(({ cards }) => [...new Map([...open.items, ...cards].map((t) => [t.key, t])).values()]);
      const keysRead = day.then(({ cards, gone }) =>
        readMilestoneKeys(
          ask,
          [...open.items, ...cards, ...gone].map((t) => t.milestoneId),
        )?.catch(() => {}),
      );
      const [outline, lines, sessions, kinds, found, { gone }] = await Promise.all([
        Promise.all([all, keysRead]).then(([tasks]) =>
          milestones(
            tasks.map((t) => ({ state: t.state, milestone: milestoneKey(t.milestoneId) })),
            roles.done,
          ),
        ),
        Promise.all([openRows, all, definitions]).then(([every, tasks]) =>
          rows(
            every.items,
            new Set(tasks.map((t) => t.key)),
            new Set(tasks.filter((t) => t.state === roles.working).map((t) => t.key)),
            tasks.filter((t) => t.state === roles.done).map((t) => t.key),
          ),
        ),
        listed<SessionV1>(ask, `${KANBAN_READS.sessions}?pageSize=${PAGE_SIZE}`, "sessions"),
        ask<TaskKindListV1>(KANBAN_READS.kinds),
        all,
        day,
      ]);
      return {
        milestones: outline ?? [],
        rows: lines,
        sessions: sessions.items,
        kindPaths: Object.fromEntries((kinds?.taskKinds ?? []).map((kind) => [upper(kind.key), kind.path])),
        // a refused read leaves them unread, so no card is judged by a budget that is not its own
        timeBudgets:
          kinds?.taskKinds && Object.fromEntries(kinds.taskKinds.map((kind) => [upper(kind.key), kind.timeBudgets])),
        cards: cardsOf(found),
        settled: gone.map((t) => settledOfV1(t, t.enteredOn)),
      };
    }

    return {
      read: {
        tasks: {
          // the older of the two: a change one of them lacks is replayed, and one it holds folds to nothing
          position: Math.min(open.position, relations.position),
          items: cardsOf(open.items),
          milestoneDone: [],
          machineTasks: [],
          settled: [],
        },
        board: { taskPrefix, roles, phaseMachine, machines: machines(), layout: [], review: null },
        milestones: null,
        sessions: null,
      },
      later,
    };
  }

  return {
    first,
    load,
    machines,
    /** A listed Task as the page's card, its key remembered for the changes that name it by UUID. */
    cardOf,
    /** A machine's record as it was read; none for one not read. */
    record: (name: string) => records.get(name),
    drawing,
    milestones,
    /** The phase rows of a Task that entered the working lane, from its own rows; none when that read fails. */
    entered: async (id: string) => phaseRows(await traceRows(ask, id).catch(() => [])),
    /**
     * The read a change of the stream waits on: the machine it names that is not yet read, or the key of its card's
     * milestone; null when it needs neither.
     */
    missing: ({
      event,
      card,
    }: {
      event?: { machine: string } | null;
      card?: object | null;
    }): Promise<unknown> | null => {
      const machine = event?.machine;
      const read = machine && machine !== "board" && !asked.has(machine) ? load([machine]) : null;
      // a failed read leaves the key unheld: the next change that names it asks again
      const keyed =
        card && "milestoneId" in card ? readMilestoneKeys(ask, [card.milestoneId as string])?.catch(() => {}) : null;
      return read || keyed ? Promise.all([read, keyed]) : null;
    },
    /** A change of the v1 stream as the page folds it; null for one of a Task the page never held. */
    changed: ({ id, event, card }: TaskChangeV1): PageChange | null => {
      const held = card ? cardOf(card) : null,
        task = held?.id ?? tasks.get(id);
      return task ? { id: task, event, card: held } : null;
    },
    every: everyMachine,
  };
}
