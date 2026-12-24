// The Kanban's reads: the View the board's config declares, then the list and detail reads the page arranges into its
// columns, stacks, holds, outline and status lines, and the reads a change of the Tasks stream calls for.
import type {
  BoardRead,
  GraphMachine,
  MachineRecord,
  MachinesV1,
  MachineRowPage,
  MachineTaskPage,
  Milestones,
  OutlineRow,
  TaskChange,
  TaskSummary,
  TaskSummaryPage,
  HarnessSessions,
} from ".";
import type { GqlRow, Read } from "./stream";
import { taskOfSummary } from "./taskChange";

/** The paths the Kanban reads, each as the OpenAPI document names it (`src/tests/templateReads.test.ts`). */
export const KANBAN_READS = {
  board: "/api/board",
  health: "/api/health",
  tasks: "/api/tasks",
  task: "/api/tasks/{id}",
  taskRows: "/api/tasks/{id}/rows",
  taskMoves: "/api/tasks/{id}/moves",
  taskRecord: "/api/tasks/{id}/record",
  milestones: "/api/milestones",
  machines: "/api/v1/machines",
  machine: "/api/machines/{name}",
  rows: "/api/machines/{name}/rows",
  sessions: "/api/sessions",
  stream: "/api/stream",
} as const;

/** The most rows a page of a list read holds. */
export const PAGE = 250;
/** How far back the finished and archived Tasks are read, in seconds: the Done column's and the header's day. */
const DAY = 86_400;
/** The status-line machines of a board whose config declares no Kanban View. */
const STATUS_MACHINES = ["harness", "ci"];

/** A read's JSON body; undefined when the server refused it. */
export type Ask = <T>(url: string) => Promise<T | undefined>;

/** The instant the day's finished and archived Tasks are read from, at `now` seconds. */
export const dayBefore = (now: number) => new Date((now - DAY) * 1000).toISOString();

export const one = (path: string, key: string) => path.replace(/\{\w+\}/, encodeURIComponent(key));

export const need = async <T>(ask: Ask, url: string): Promise<T> => {
  const body = await ask<T>(url);
  if (body === undefined) throw new Error(`no answer: ${url}`);
  return body;
};

/** Every Task a list read keeps, over all its pages, and the stream position its first page was read at. */
export async function every(ask: Ask, path: string, query = "") {
  const url = `${path}?${query}limit=${PAGE}`;
  const first = await need<TaskSummaryPage>(ask, url);
  const items = [...first.items];
  for (let next = first.next; next;) {
    const page = await need<TaskSummaryPage>(ask, `${url}&cursor=${encodeURIComponent(next)}`);
    items.push(...page.items);
    next = page.next;
  }
  return { position: first.position, items };
}

/** A state's name as the server titles it: its label, else its id with spaces, every word capitalised. */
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
  }[];
  transitions: { event: string; from: string | string[]; to: string }[];
  writers?: { event: string; actor: string }[];
  launches?: { name: string; skill: string; machine?: string | null }[];
}

/** A machine's record as the page draws a machine. */
export function machineOf(record: MachineRecord): GraphMachine {
  const { name, source, children, layout, geometry } = record;
  const { states, transitions, writers = [], launches = [] } = record as unknown as Rows;
  const rests = new Set((layout?.rests ?? []) as string[]);
  const order = states.map((s) => s.id);
  const written: Record<string, object[]> = {};
  for (const { event, ...writer } of writers) (written[event] ??= []).push(writer);
  return {
    name,
    ...(source ? { source } : {}),
    states: states.map((s) => ({
      id: s.id,
      name: titled(s.id, s.label),
      initial: !!s.initial,
      final: !!s.final || rests.has(s.id),
      priority: s.priority ?? 0,
      role: rests.has(s.id) ? "final" : s.initial ? "initial" : (s.role ?? (s.final ? "final" : null)),
      ...(s.hidden ? { hidden: true } : {}),
    })),
    // by source state, the order the Star Map lays them out in: a record lists them by event
    transitions: transitions
      .flatMap(({ event, from, to }) => [from].flat().map((at) => ({ source: at, target: to, event })))
      .sort((a, b) => order.indexOf(a.source) - order.indexOf(b.source)),
    ledger: geometry?.ledger ?? {},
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

/** A listed Task as the Kanban holds it: its closed time in the lane it is in from `stateTime`. */
export const kanbanCard = (t: TaskSummary) => ({ ...t, worked: t.stateTime });

/** One connection's Kanban reads over `ask`, holding the machines it has read. */
export function kanbanReads(ask: Ask) {
  const records = new Map<string, MachineRecord>(),
    drawn = new Map<string, GraphMachine>();
  const asked = new Map<string, Promise<void>>();
  let status: string[] = STATUS_MACHINES;
  /** `machines` as last built; a record read since voids it. */
  let built: GraphMachine[] | null = null;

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

  /** The `done` and `total` of each milestone a Task not Done names; undefined when the read failed. */
  async function milestones(
    cards: Iterable<{ state: string; milestone?: string | null }>,
    done: string | null | undefined,
  ): Promise<OutlineRow[] | undefined> {
    const ids = [...new Set([...cards].flatMap((c) => (c.state !== done && c.milestone ? [c.milestone] : [])))].sort();
    if (!ids.length) return [];
    const read = await ask<Milestones>(
      `${KANBAN_READS.milestones}?ids=${ids.map(encodeURIComponent).join(",")}&limit=${PAGE}`,
    ).catch(() => undefined);
    return read?.items.map((m) => ({ milestone: m.key, done: m.done ?? 0, total: m.total ?? 0 }));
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

  /** The status machines' rows of the Tasks `ids`, read by name. */
  async function named(ids: string[]): Promise<GqlRow[]> {
    // a request line holds only so many ids
    const queries = Array.from({ length: Math.ceil(ids.length / PAGE) }, (_, i) =>
      ids
        .slice(i * PAGE, (i + 1) * PAGE)
        .map((id) => `task=${encodeURIComponent(id)}`)
        .join("&"),
    );
    const pages = await Promise.all(
      status
        .filter((n) => drawn.has(n))
        .flatMap((name) =>
          queries.map((query) => need<MachineTaskPage>(ask, `${one(KANBAN_READS.rows, name)}?${query}`)),
        ),
    );
    return pages.flatMap((page) => page.items as GqlRow[]);
  }

  /**
   * The status machines' rows of the Tasks `ids` that have one, and the phase rows of the Tasks of `working`, from one
   * read of every open Task's rows. That read leaves out a Done Task, so those of `done` have theirs read by name. A
   * refused read drops the connection, rather than leave the status lines blank.
   */
  async function rows(ids: Set<string>, working: Set<string>, done: string[]): Promise<GqlRow[]> {
    const [open, finished] = await Promise.all([
      need<MachineRowPage>(ask, `${one(KANBAN_READS.rows, "-")}?open=true`),
      named(done),
    ]);
    const read = open.items as unknown as GqlRow[];
    const found = [...read.filter((r) => status.includes(r.machine) && ids.has(r.id)), ...finished].filter(
      (r) => (r.steps ?? 0) > 0,
    );
    return [...found.map((r) => ({ ...r, trail: [] })), ...(await phaseRows(read.filter((r) => working.has(r.id))))];
  }

  /**
   * The Board as the Kanban draws it; throws when a read it cannot draw without is refused. The cards draw from
   * `read` alone; `later` adds the board's submachines and the phases' machines and rows, the status lines, the harness sessions and the milestones' counts, which fill in behind them.
   */
  async function first(
    since: string,
  ): Promise<{ read: Read; later: Promise<Pick<Read, "milestones" | "sessions"> & { rows: GqlRow[] }> }> {
    const board = await need<BoardRead>(ask, KANBAN_READS.board);
    const view = board.views.kanban,
      path = view?.list.path ?? KANBAN_READS.tasks,
      done = board.roles.done;
    status = view?.machines ?? STATUS_MACHINES;
    const [open, finished] = await Promise.all([
      every(ask, path),
      every(ask, path, `completeTime=${since}&`),
      load(["board", "ci", ...status]),
    ]);
    // without its machine the page would draw no card and call the Board live
    if (!drawn.has("board")) throw new Error("no answer: the board's machine");
    const listed = new Set(open.items.map((t) => t.id)),
      gone = finished.items.filter((t) => !listed.has(t.id) && t.state === done);
    const working = new Set(open.items.filter((t) => t.state === board.roles.working).map((t) => t.id));
    const later = Promise.all([
      milestones(open.items, done),
      rows(
        listed,
        working,
        open.items.filter((t) => t.state === done).map((t) => t.id),
      ),
      need<HarnessSessions>(ask, KANBAN_READS.sessions),
    ]).then(([outline, lines, sessions]) => ({ milestones: outline ?? [], rows: lines, sessions: sessions.items }));
    later.catch(() => {}); // unheard when the connection ends before it is awaited
    return {
      read: {
        tasks: {
          position: open.position,
          items: open.items.map((t) => taskOfSummary(kanbanCard(t))),
          milestoneDone: [],
          archivedToday: 0,
          machineTasks: [],
          settled: gone.map(({ id, state, entered, title, model, effort, milestone, labels }) => ({
            id,
            state,
            at: entered ?? null,
            created: null,
            title,
            model,
            effort,
            milestone: milestone ?? "",
            labels,
          })),
        },
        board: { taskPrefix: board.taskPrefix, roles: board.roles, machines: machines(), layout: [], review: null },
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
    /** A machine's record as it was read; none for one not read. */
    record: (name: string) => records.get(name),
    milestones,
    /** The phase rows of a Task that entered the working lane, from its own rows; none when that read fails. */
    entered: async (id: string) => {
      const page = await ask<MachineTaskPage>(one(KANBAN_READS.taskRows, id)).catch(() => undefined);
      return phaseRows((page?.items ?? []) as GqlRow[]);
    },
    /** The machines a change of the stream names that are not yet read. */
    missing: ({ event }: TaskChange) =>
      [event?.machine].filter((n): n is string => !!n && n !== "board" && !asked.has(n)),
    /** Reads every machine the board draws: the Jobs view names each one a job touches. */
    async every() {
      // the server's largest page of definitions
      const url = `${KANBAN_READS.machines}?view=FULL&pageSize=25`;
      let token = "";
      do {
        const next = token ? `&pageToken=${encodeURIComponent(token)}` : "";
        const page = await ask<MachinesV1>(url + next).catch(() => undefined);
        // a list asked without `archived` holds definitions alone, no retired machine's row
        for (const found of (page?.machines ?? []) as MachineRecord[]) {
          hold(found);
          asked.set(found.name, Promise.resolve());
        }
        token = page?.nextPageToken ?? "";
      } while (token);
    },
  };
}
