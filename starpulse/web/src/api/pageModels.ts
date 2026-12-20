// The models the page draws, written here because the OpenAPI document names none of them: the page builds most from the list and
// detail reads, and a machine read's `geometry` carries its levels and review as untyped JSON.
import type { TrailStep } from ".";
import type { Cue, Domain, JobRow, JsonValue, Machine, Pool, Roles } from "./types.gen";

/** The Board laid out in `lines` lines of states. */
export type BoardLevel = {
    lines: number;
    /** The canvas shape this layout was made for: its width over its height. */
    shape: number;
    /** The sky's width, in sky units. */
    width: number;
    /** The sky's height, in sky units. */
    height: number;
    /** The zoom this line count holds down to. */
    zoom: number;
    states: BoardPlace[];
    paths: BoardRoute[];
};

export type BoardPlace = {
    /** The Board state's id. */
    id: string;
    x: number;
    y: number;
    /** The sun's radius, in sky units. */
    r: number;
    /** The state's footprint radius, in sky units. */
    R: number;
    /** The state's name broken into lines, then its count's. */
    lines: BoardSunLine[];
};

/** One entry of a Biggest blockers ranking: a task and the tasks drawn under it. */
export type ClusterBlocker = {
    id: string;
    held: number;
};

/** One linked open task, drawn once under the blocker it waits on that holds the most. `count` is the tasks in its group, itself included; `held` those under it, `heldDirect` the ones drawn directly under it. `waitsOn` are its open blockers, `alternates` those among them it is not drawn under, `upstream` and `downstream` every task it waits on or that waits on it through any depth. `blockers` ranks the tasks of its group, empty for a task holding none. `polygon` is its outline on the unit circle, and `own` the task's own cell inside it when it holds others (None when it holds none, its `polygon` being its cell). `drill` is the task and every task under it laid out again on the whole circle, a group before the cells inside it, drawn when the operator drills into it (empty for a task holding none). */
export type ClusterCell = {
    id: string;
    title: string;
    state: string;
    lane: string;
    type: string;
    milestone: string | null;
    count: number;
    held: number;
    heldDirect: number;
    waitsOn: string[];
    drawnUnder: string | null;
    alternates: string[];
    upstream: string[];
    downstream: string[];
    blockers: ClusterBlocker[];
    polygon: [
        number,
        number
    ][];
    own: [
        number,
        number
    ][] | null;
    drill: ClusterPlace[];
    children: ClusterCell[];
};

/** Where a drill draws one task: `polygon` its outline on the unit circle and `own` its own cell inside it when it holds others (None when it holds none), as `ClusterCell` has them on the board. */
export type ClusterPlace = {
    id: string;
    polygon: [
        number,
        number
    ][];
    own: [
        number,
        number
    ][] | null;
};

/** One connected group of linked open work: `id` its largest root, `name` the milestone most of it shares else that root, `count` its tasks, `incident` set when a root owns an incident a task is parked on, `polygon` its outline on the unit circle, `drill` its roots and every task under them laid out again on the whole circle, a group before the cells inside it. */
export type ClusterSector = {
    id: string;
    name: string;
    count: number;
    incident: boolean;
    blockers: ClusterBlocker[];
    polygon: [
        number,
        number
    ][];
    drill: ClusterPlace[];
    roots: ClusterCell[];
};

/** `open` the Board's open tasks, `linked` those drawn, `blockers` the Biggest blockers of the whole Board. */
export type ClustersModel = {
    open: number;
    linked: number;
    blockers: ClusterBlocker[];
    sectors: ClusterSector[];
};

/** A machine the page draws; `name` is the machine's key. */
export type GraphMachine = Machine & { name: string };

export type JobsModel = {
    rows: JobRow[];
    panes: JobPanes;
    domainCounts: DomainCount[];
    domains: Domain[];
    cues: Cue[];
    pools: Pool[];
    error: string | null;
};

/** `holds` is each task's count of Waiting tasks held, `cross` each Waiting task's Waiting dependencies in other milestones. */
export type KanbanModel = {
    taskPrefix: string;
    roles: Roles;
    machines: GraphMachine[];
    settled: SettledTask[];
    milestoneDone: MilestoneCount[];
    archivedToday: number;
    stacks: WaitingStack[];
    holds: {
        [key: string]: number;
    };
    holders: Holder[];
    outline: OutlineRow[];
    options: FilterOptions;
    cross: {
        [key: string]: string[];
    };
    columns: Column[];
    off: JsonValue[];
    rows: MachineTask[];
};

export type OutlineRow = {
    milestone: string;
    done: number;
    total: number;
};

/** The phases laid out as the Board's states are: `states` are the phase suns and `paths` the flow lines between them. */
export type ProgressLayout = {
    lines: number;
    /** The canvas shape this layout was made for: its width over its height. */
    shape: number;
    /** The sky's width, in sky units. */
    width: number;
    /** The sky's height, in sky units. */
    height: number;
    /** The zoom this line count holds down to. */
    zoom: number;
    states: BoardPlace[];
    paths: BoardRoute[];
    branches: ProgressBranch[];
    edges: ProgressEdge[];
};

/** The In Progress level: empty when the Board declares no phase machine. */
export type ProgressModel = {
    layout: ProgressLayout[];
    /** The qa machine's lenses, in the order it awaits them. */
    lenses: string[];
    tasks: ProgressTask[];
};

/** The Review level on a reference sky: its sun, and its lines, the way in first, then the ways out in the order they draw. A Review task is a still dot round the sun, listed by the page from its tasks. */
export type ReviewLevel = {
    /** The Review state's id. */
    state: string;
    width: number;
    height: number;
    sun: ReviewSun;
    lines: ReviewLine[];
};

/** One task of a machine other than the board, as the stored body draws it under `machine`. */
export type MachineTask = {
    machine: string;
    id: string;
    title: string;
    model: string;
    /**
     * The board task it is tied to, null when none.
     * @default null
     */
    task?: string | null;
    state: string;
    steps: number;
    /** Format: date-time */
    active: number;
    trail: TrailStep[];
};

/** One finished task of the last day, as the stored board body's `settled` map holds it. `state` is `completed` or the other settled state, `at` when it settled and `created` when it was made (null when the read model does not hold it). */
export type SettledTask = {
    id: string;
    state: string;
    /** @default null */
    at?: number | null;
    /** @default null */
    created?: number | null;
    title: string;
    model: string;
    /** @default  */
    effort?: string;
    milestone: string;
    labels: string[];
};

/** One milestone's count of tasks completed in the last day. */
export type MilestoneCount = {
    milestone: string;
    done: number;
};

export type BoardRoute = {
    source: string;
    target: string;
    /** The Board path's bends from its source's edge to its target's. */
    bends: BoardPoint[];
};

export type BoardSunLine = {
    text: string;
    /** The line's text size, in sky units. */
    size: number;
    /** The line's centre, as an offset from the sun's centre. */
    y: number;
    /** True for the task count's line, false for a name's. */
    sub: boolean;
};

/** The names of the jobs in each pane, in the order the pane draws them. */
export type JobPanes = {
    processing: string[];
    idle: string[];
};

export type DomainCount = {
    domain: string;
    count: number;
};

/** Waiting tasks of one milestone folded under their first blocker: `top` waits on nothing else Waiting there, `members` (the top first) are in unblock order, `links` each member's Waiting dependencies in the milestone. */
export type WaitingStack = {
    top: string;
    members: string[];
    links: {
        [key: string]: string[];
    };
};

/** A task at the bottom of the Waiting chains and how many Waiting tasks it holds. */
export type Holder = {
    id: string;
    holds: number;
};

/** What the filter menus offer, counted over the Cards the columns draw. */
export type FilterOptions = {
    assignees: ValueCount[];
    milestones: ValueCount[];
    labels: LabelCount[];
};

export type Column = {
    state: string;
    label: string;
    count: number;
    stacks: MilestoneStack[];
};

/** A side machine's stations, in a row off the sun of the phase it runs beside. */
export type ProgressBranch = {
    machine: string;
    phase: string;
    /** One for each state of the machine, in the order of its states. */
    stations: BoardPoint[];
};

/** A Board state that enters the working state (`entry`, joined to the first phase) or is left for (`exit`, joined to the last), as a path to the pane's edge. */
export type ProgressEdge = {
    /** @enum {string} */
    side: "entry" | "exit";
    /** The Board state's id. */
    state: string;
    name: string;
    phase: string;
    /** The path's bends: from the pane's edge to the sun for an entry, from the sun to the edge for an exit. */
    bends: BoardPoint[];
};

export type ProgressTask = {
    id: string;
    /** The phase machine's state the Task is in; a Task in none it draws is in its first. */
    phase: string;
    /** The side machine the Task is in, none when it is in no unfinished one. */
    branch: string | null;
    /** The state of `branch` the Task stands at. */
    station: string | null;
    /** In qa, the count of the `ROUND_STARTED` events recorded for the Task, at least one; none out of qa. */
    round: number | null;
    /** In qa, each lens's state in the last round, by lens; none out of qa. */
    lenses: {
        [key: string]: "queued" | "running" | "PASS" | "CHANGES" | "TIMED_OUT" | "skipped";
    } | null;
};

export type ReviewSun = {
    x: number;
    y: number;
    /** The sun's radius, in sky units. */
    r: number;
    /** The name, then the count, whose text is the page's. */
    lines: BoardSunLine[];
};

/** One way a task enters Review or leaves it, drawn from its dock on the sun to the edge of the canvas at height `y`. */
export type ReviewLine = {
    /** The Board state at the line's other end. */
    state: string;
    label: string;
    /** The Board events the line carries. */
    events: string[];
    /** True for the way in, false for a way out. */
    into: boolean;
    /**
     * The side of the sky it reaches: -1 left, 1 right.
     * @enum {integer}
     */
    side: -1 | 1;
    dock: BoardPoint;
    /** The height, in sky units, where it meets the edge of the canvas. */
    y: number;
    /** The curve's bend, as a share of the line's length, to the left of its way. */
    bend: number;
};

export type BoardPoint = {
    x: number;
    y: number;
};

export type ValueCount = {
    value: string;
    count: number;
};

export type LabelCount = {
    label: string;
    count: number;
};

export type MilestoneStack = {
    milestone: string | null;
    cards: JsonValue[];
};
