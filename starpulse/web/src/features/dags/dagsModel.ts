// What the Jobs view keeps of a job's page: the model of the jobs (`api/jobs` builds its rows and panes from what each job states), the filters
// and the phone layout laid over it, the Board ties of a job and where a step sits in its star map. The server decides each job's phase and run
// lines; a filter or a phone's width decides only which of the rows draw and where they sit.
import { BOARD_COLOR } from "../../render/scene";
import { runner } from "../../render/panels";
import type { Sky } from "../../render/sky";
import type { DagStep, JobFacts, JobRow, JobRun, JobsModel, Machine, Rerun } from "../../api";
import { upper } from "../../shared/upper";

/** Everything the Jobs view reads: the model of the jobs, each machine the Board ties read and the server's clock. */
export interface DagData {
  model: JobsModel;
  flows: { name: string; machine: Machine }[];
  now: number;
}

/** What each job's row says about its schedule, its last 24 hours and its rerun. */
export type DagFacts = JobFacts;
/** One job as its row. */
export type Row = JobRow;
export type Phase = Row["phase"];

/** The model of a page that has read no jobs. */
const NO_JOBS: JobsModel = {
  rows: [],
  panes: { processing: [], idle: [] },
  domainCounts: [],
  domains: [],
  cues: [],
  pools: [],
  error: null,
};

/** The page's Jobs data: the sky's model of the jobs (an empty one before the jobs are read) and the machines the Board ties read from it; a machine's tasks stay behind, so a task move does not redraw the view. */
export const dagData = (sky: Sky): DagData => ({
  model: sky.jobs ?? NO_JOBS,
  flows: Object.values(sky.flows).map((f) => ({ name: f.name, machine: f.machine })),
  now: sky.now,
});

/** Whether a job's last run has left the last 24 hours with none in flight: the list holds it no longer. */
export const agedOut = (r: Row, now: number) =>
  upper(r.phase) !== "RUNNING" && upper(r.phase) !== "QUEUED" && now - (r.finishedOn || r.startedOn) > 86_400;

export { runner };
export const short = (n: string) => n.replace(/^[^/]+\//, "");

/** The rows a search and a Domain choice leave; the search reads a job's name, its steps, its domain and its process. */
export function filterRows(all: Row[], f: { q?: string; dom?: string | null }): Row[] {
  const needle = (f.q ?? "").trim().toLowerCase();
  return all.filter(
    (r) =>
      (!f.dom || r.domain === f.dom) &&
      (!needle ||
        r.name.toLowerCase().includes(needle) ||
        r.domain.toLowerCase().includes(needle) ||
        (r.process ?? "").toLowerCase().includes(needle) ||
        r.job.steps.some((x) => x.name.toLowerCase().includes(needle))),
  );
}

export interface Panes {
  /** The jobs with a run in flight, ordered by group, the one that began first on top of its group and a queued job last. */
  processing: Row[];
  /** Every other job, ordered by group then name. */
  idle: Row[];
}

/** The server's two panes holding only the rows `kept` leaves, in the server's order. */
export function panesOf(model: JobsModel, kept: Row[]): Panes {
  const by = new Map(kept.map((r) => [r.name, r]));
  const pane = (names: string[]) => names.flatMap((n) => by.get(n) ?? []);
  return { processing: pane(model.panes.processing), idle: pane(model.panes.idle) };
}

/** The caption each row of a pane opens its group with, null for the rows that continue one: its `group` wherever the group changes. */
export function captions(rs: Row[]): (string | null)[] {
  let last = "";
  return rs.map((r) => {
    const open = r.group !== last;
    last = r.group;
    return open ? r.group : null;
  });
}

/** Where a row sits on the stage: its column, the slots of header above it (`hs`), its slot down the column and the caption bands above that slot (`k`). `band` is whether its slot opens with a caption band, which the other pane's row of the slot may be the one to need. */
export interface Place {
  col: 0 | 1;
  hs: number;
  slot: number;
  k: number;
  band: boolean;
}

/** Every row's place by DAG name, and each pane's header as `processing-head` and `idle-head`, and the empty Processing pane's hint as `processing-hint`. Beside each other, the Processing row and the Idle row of one index share a slot, so they share a top; a slot spends a caption band only when a row of either pane opens a group there, so rows of one group sit one pitch apart. At a phone's width Idle stacks under Processing, which keeps a slot for its hint when empty. `bands` is the stage's count of caption bands. */
export function places(p: Panes, phone: boolean): { at: Map<string, Place>; bands: number } {
  const open = (rs: Row[]) => captions(rs).map((c) => c !== null);
  const below = phone ? Math.max(p.processing.length, 1) : 0;
  const slots = phone ? below + p.idle.length : Math.max(p.processing.length, p.idle.length, 1);
  const band: boolean[] = Array.from({ length: slots }, () => false);
  open(p.processing).forEach((o, i) => {
    band[i] = band[i] || o;
  });
  open(p.idle).forEach((o, i) => {
    band[below + i] = band[below + i] || o;
  });
  const above = (slot: number) => band.slice(0, slot).filter(Boolean).length;
  const place = (col: 0 | 1, hs: number, slot: number): Place => ({
    col,
    hs,
    slot,
    k: above(slot),
    band: band[slot] ?? false,
  });
  const at = new Map<string, Place>();
  p.processing.forEach((r, slot) => at.set(r.name, place(0, 1, slot)));
  p.idle.forEach((r, slot) => at.set(r.name, place(phone ? 0 : 1, phone ? 2 : 1, below + slot)));
  at.set("processing-head", { col: 0, hs: 0, slot: 0, k: 0, band: false });
  at.set(
    "idle-head",
    phone
      ? { col: 0, hs: 1, slot: below, k: above(below), band: false }
      : { col: 1, hs: 0, slot: 0, k: 0, band: false },
  );
  at.set("processing-hint", { col: 0, hs: 1, slot: 0, k: Number(band[0]), band: false });
  return { at, bands: above(slots) };
}

/** Where a DAG touches the Board: the event that cues it, the transitions it writes, the skill it launches. `ev` is the event a cue or a write is tied by. */
export interface Tie {
  kind: "cue" | "writes" | "launches" | "acts";
  text: string;
  note: string;
  color: string;
  ev?: string;
}

export function ties(data: DagData, name: string): Tie[] {
  const out: Tie[] = [];
  const board = data.flows.find((f) => f.name === "board")?.machine;
  const stateName = (m: Machine, id: string) => m.states.find((x) => x.id === id)?.name ?? id;
  for (const c of data.model.cues)
    if (c.dag === name)
      out.push({
        kind: "cue",
        ev: c.event,
        text: `on ${c.event}`,
        note: `${c.on}; the task lands in ${board ? stateName(board, c.state) : c.state}`,
        color: BOARD_COLOR[c.state] ?? "var(--slate)",
      });
  for (const f of data.flows) {
    const m = f.machine;
    for (const [ev, ws] of Object.entries(m.writers ?? {}))
      if (ws.some((w) => w.actor === name)) {
        const t = m.transitions.find((x) => x.event === ev);
        out.push({
          kind: "writes",
          ev: t ? ev : undefined,
          text: t ? stateName(m, t.target) : ev,
          note: t
            ? `${ev}: ${stateName(m, t.source)} → ${stateName(m, t.target)}${f.name === "board" ? "" : ` (${f.name})`}`
            : ev,
          color: (t && BOARD_COLOR[t.target]) ?? "var(--agent)",
        });
      }
    const l = m.launches?.[name];
    if (l)
      out.push({
        kind: "launches",
        text: l.skill,
        // a step machine is no flow of the page, so the note does not name it
        note: data.flows.some((o) => o.name === l.machine)
          ? `launches ${l.skill}, which runs the ${l.machine} machine`
          : `launches ${l.skill}`,
        color: "var(--agent)",
      });
  }
  if (board?.dagActors?.includes(name) && !out.some((t) => t.kind === "writes"))
    out.push({ kind: "acts", text: "Board", note: "acts on Board tasks", color: "var(--agent)" });
  const seen = new Set<string>();
  out.sort((a, b) => Number(!a.ev) - Number(!b.ev));
  return out.filter((t) => !seen.has(t.kind + t.text + (t.ev ?? "")) && seen.add(t.kind + t.text + (t.ev ?? "")));
}

/** How long a run took, so far while it is live: empty when the run has no start or no end to read. */
export function runTook(x: JobRun, now: number) {
  const end = x.live ? now : x.endedOn;
  return x.startedOn === null || end === null ? "" : took(x.startedOn, end);
}

export function ago(now: number, t: number) {
  const s = Math.max(0, now - t);
  if (s < 45) return "just now";
  if (s < 3600) return `${Math.round(s / 60)}m ago`;
  if (s < 86400 * 2) return `${Math.round(s / 3600)}h ago`;
  return `${Math.round(s / 86400)}d ago`;
}
export function took(a: number, b: number) {
  const s = Math.max(0, Math.round(b - a));
  if (s < 60) return `${s}s`;
  if (s < 3600) return `${Math.floor(s / 60)}m ${s % 60}s`;
  return `${Math.floor(s / 3600)}h ${Math.floor((s % 3600) / 60)}m`;
}

/** Steps placed by depth (longest path from a root): one column per depth, a wide fan folded into a small cluster of `rows`-high
 *  sub-columns `sub` apart, the columns spread `gap` apart at most so the whole fits `w`. With `px` (a label's width per character)
 *  each gap first makes room for its two columns' names (a step's `label` where it has one): in full beside a stacked column, and in half between two single steps,
 *  whose names then alternate above and below (`up`). Columns that would cross `wrap` continue on a band below, `LANE` lower so a link into it
 *  runs along its top (`bus`); a lone band keeps its steps on `h / 2`, and `tall` is every band's `chartHeight` stacked. */
export function place(
  steps: DagStep[],
  w: number,
  h: number,
  pad: number,
  rows: number,
  sub: number,
  gap: number,
  gy: number,
  px = 0,
  label: Record<string, string> = {},
  wrap = Infinity,
) {
  const by = Object.fromEntries(steps.map((x) => [x.name, x]));
  const depth: Record<string, number> = {};
  const dep = (n: string, seen = new Set<string>()): number => {
    if (n in depth) return depth[n];
    if (seen.has(n)) return 0;
    seen.add(n);
    return (depth[n] = Math.max(0, ...(by[n]?.depends ?? []).filter((p) => by[p]).map((p) => dep(p, seen) + 1)));
  };
  steps.forEach((x) => dep(x.name));
  const cols: string[][] = [];
  for (const x of steps) (cols[depth[x.name]] ??= []).push(x.name);
  const span = cols.map((c) => (Math.ceil(c.length / rows) - 1) * sub);
  const lw = cols.map((c) => px * Math.max(...c.map((n) => (label[n] ?? n).length)));
  const lone = (d: number) => cols[d].length === 1;
  const floor = cols
    .slice(1)
    .map((_, i) =>
      !px
        ? sub
        : lone(i) && lone(i + 1)
          ? Math.max(9.5 * px, (lw[i] + lw[i + 1]) / 4 + 8)
          : (lw[i] + lw[i + 1]) / 2 + 14,
    );
  const extra =
    Math.max(0, w - 2 * pad - span.reduce((a, b) => a + b, 0) - floor.reduce((a, b) => a + b, 0)) /
    Math.max(1, floor.length);
  const gx = floor.map((f) => f + Math.min(extra, Math.max(0, gap - f)));
  const alt = !!px && gx.some((g, i) => lone(i) && lone(i + 1) && g < (lw[i] + lw[i + 1]) / 2 + 8);
  const colX: number[] = [],
    colBand: number[] = [],
    bandWide: number[] = [];
  let x0 = pad;
  cols.forEach((c, d) => {
    if (d && x0 + span[d] + pad > wrap + 0.5) x0 = pad;
    colBand[d] = d && x0 === pad ? colBand[d - 1] + 1 : (colBand[d - 1] ?? 0);
    colX[d] = x0;
    bandWide[colBand[d]] = Math.max(bandWide[colBand[d]] ?? 1, Math.min(rows, c.length));
    x0 += span[d] + (gx[d] ?? 0);
  });
  const heights = bandWide.map((wide, b) => chartHeight(wide) + (b ? LANE : 0));
  const tops = heights.map((_, b) => heights.slice(0, b).reduce((a, x) => a + x, 0));
  const mid = (b: number) =>
    tops.length === 1 ? h / 2 : tops[b] + (b ? LANE : 0) + (chartHeight(bandWide[b]) - 12) / 2;
  const at: Record<string, { x: number; y: number }> = {},
    band: Record<string, number> = {};
  cols.forEach((c, d) =>
    c.forEach((name, i) => {
      band[name] = colBand[d];
      at[name] = {
        x: colX[d] + Math.floor(i / rows) * sub,
        y: mid(colBand[d]) + ((i % rows) - (Math.min(rows, c.length - Math.floor(i / rows) * rows) - 1) / 2) * gy,
      };
    }),
  );
  const up = (name: string) => alt && lone(depth[name]) && depth[name] % 2 === 1;
  const ends = cols.map((_, d) => colX[d] + span[d] + pad);
  return {
    at,
    up,
    label,
    band,
    tops,
    tall: heights.reduce((a, x) => a + x, 0),
    bus: (b: number) => tops[b] + LANE / 2,
    cols: cols.length,
    wide: Math.max(1, ...bandWide),
    span: Math.max(0, ...ends),
  };
}

/** The strip above a wrapped band that a link into it runs along. */
const LANE = 16;

/** The most characters a step's label in the modal shows; its full name stays in the step's tooltip. */
export const LABEL_MAX = 32;

/** Each step's label in the modal: what follows its parent's name and ` / ` when another step is that parent (a GitHub job's steps are
 *  named `<job> / <step>`), cut to `LABEL_MAX` with an ellipsis, so a long prefix shared down a chain is said once. */
export function stepLabels(steps: DagStep[]): Record<string, string> {
  const names = new Set(steps.map((s) => s.name));
  const label = (name: string) => {
    const parent = [...name.matchAll(/ \/ /g)].map((m) => m.index).findLast((i) => names.has(name.slice(0, i)));
    const tail = parent === undefined ? name : name.slice(parent + 3);
    return tail.length <= LABEL_MAX ? tail : `${tail.slice(0, LABEL_MAX - 1)}…`;
  };
  return Object.fromEntries(steps.map((s) => [s.name, label(s.name)]));
}

/** The modal's chart: a label `px` wide a character, a folded fan's sub-columns a longest label apart, at most five steps high, wrapping at `wrap`. */
export function bigPlace(steps: DagStep[], w: number, h: number, px: number, wrap = Infinity) {
  const label = stepLabels(steps),
    lw = px * Math.max(0, ...Object.values(label).map((l) => l.length));
  return place(steps, w, h, Math.max(44, lw / 2 + 6), 5, Math.max(92, lw + 16), 120, 40, px, label, wrap);
}

/** The modal chart's height: the five-high fan of a folded cluster, or room for one row of steps and their names. */
export const chartHeight = (wide: number) => Math.max(110, 74 + (wide - 1) * 40);

/** What a DAG declares about a rerun, as the modal header says it; null for a DAG that declares nothing, so the view makes no claim for it. */
export const rerunLine = (x: Rerun | null) =>
  !x ? null : x.key ? `once per ${x.key}` : x.repeats ? `repeats on rerun · ${x.repeats}` : "safe to rerun";

/** What a step's line adds to its history: the precondition that may skip it, the lock it takes, and the repeat the DAG declares at it. */
export const stepNote = (s: DagStep, x: Rerun | null) =>
  [
    s.precondition && `when ${s.precondition}`,
    s.lock && `lock ${s.lock}`,
    x?.repeats && x.step === s.name && `repeats · ${x.repeats}`,
  ]
    .filter(Boolean)
    .join(" · ");
