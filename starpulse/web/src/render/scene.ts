// Where everything on a level sits, ported from the approved round-13 mockup:
// the Board's states as galaxies, and the levels of suns below it: the In Progress
// phases, a phase's skills and one machine's states.
import { drawnFlow, sunName, type Level } from "./levels";
import { SCALE } from "../features/admin/adminPrefs";
import {
  countText,
  daily,
  drawnOn,
  entry,
  initialOf,
  phaseAt,
  stale,
  stateCount,
  storedOf,
  todayCount,
  working,
  type Move,
  type Moves,
  type Sky,
} from "./sky";
import { BOARD_COLOR, MUTED, PHASE } from "./palette";
import type { BoardLevel, BoardPlace, ProgressLayout, RawTask, ReviewLevel, Transition, Writer } from "../api";

export const TAU = Math.PI * 2;
export { BOARD_COLOR } from "./palette";
/** Where a task's lifecycle ends, drawn as a black hole: a final Board state, Done once the board machine declares it final. A nested
 *  machine's final state is not one: it hands its task back to the state that runs the machine. */
export const terminal = (s: { final: boolean; flow?: string }) => s.final && !s.flow;

export interface Pt {
  x: number;
  y: number;
}
/** Points grouped by the `cell`-sized square each lies in, so a search looks only at the squares it reaches. */
export type Bins = Map<number, Pt[]>;
export const binKey = (i: number, j: number) => (i + 32768) * 65536 + j + 32768;
export function binPoint(bins: Bins, p: Pt, cell: number) {
  const k = binKey(Math.floor(p.x / cell), Math.floor(p.y / cell)),
    held = bins.get(k);
  if (held) held.push(p);
  else bins.set(k, [p]);
}
export interface Curve {
  p0: Pt;
  c: Pt;
  p1: Pt;
}
/** Anything tasks orbit: a Board state or a state level's sun. */
export interface Host extends Pt {
  name: string;
  R: number;
  r?: number;
  color?: string;
  rim?: number;
  rings?: number[];
}
export interface Galaxy extends Host {
  id: string;
  r: number;
  /** Its count (`stateCount`): on a starting state the day's arrivals, drawn where they went; on any other its tasks, and on a terminal state the day's arrivals there too. */
  n: number;
  /** On a starting or terminal state, the day's arrivals there; absent on any other. */
  today?: number;
  color: string;
  final: boolean;
  subs: string[];
  hangarR: number;
  visR: number;
  /** Where its paths end: just outside what it draws, which is its sun or its outermost ring of tasks. */
  edge: number;
  /** The lines of its name and count, stacked about its centre inside its sun. */
  text: SunLine[];
  /** The events that take the state back to itself: drawn nowhere, listed in the state's tooltip, as a machine level lists them. */
  loops: string[];
}
export interface Sun extends Host {
  id: string;
  final: boolean;
  r: number;
  /** Its count (`stateCount`): on a starting state the day's arrivals, drawn where they went; on any other its tasks, and on a terminal state the day's arrivals there too. */
  n: number;
  /** On a starting or terminal state, the day's arrivals there; absent on any other. */
  today?: number;
  color: string;
  /** The Review level's name and count lines, as the server set them. */
  text?: SunLine[];
}
/** One Board path per ordered pair of states: every event between them, and every writer with the event it writes. */
export const merged = (trs: Transition[], writers: Record<string, Writer[]>): BEdge[] => {
  const by = new Map<string, BEdge>();
  for (const t of trs) {
    const k = `${t.source}>${t.target}`,
      m = by.get(k) ?? { source: t.source, target: t.target, event: "", events: [], writers: [] };
    by.set(k, m);
    m.events.push(t.event);
    for (const w of writers[t.event] || []) m.writers.push({ ...w, event: t.event });
  }
  return [...by.values()].map((m) => ({ ...m, event: m.events.join(" · ") }));
};
/** A Board transition: a curve between two galaxies, a self-transition (never drawn), or a path off a state level's screen edge. */
export interface BEdge extends Transition, Partial<Curve> {
  /** Every event between its two states, in that direction; `event` joins them for the hover. */
  events: string[];
  /** Every writer of those events, with the event it writes. */
  writers: (Writer & { event: string })[];
  /** A stay in one state: never drawn, only kept to name its writers' criteria. */
  loop?: boolean;
  /** On a skill's steps, whether the one line stands for a move each way: it is headed at both ends. */
  both?: boolean;
  busy?: boolean;
  lab?: { name: string; x: number; y: number; align?: "left" | "right" };
  /** On the Review level: where the server docked the path on the sun and which side of the sky it runs to, in sky units. */
  reach?: { dock: Pt; y: number; side: number; bend: number; into: boolean };
}
export interface Arrive extends Pt {
  r?: number;
  col: string;
  age: number;
}
/** How wide a task's dot is drawn. */
export const dotR = (k: { big: boolean }) => (k.big ? 4.2 : 2.6);
/** A task orbiting its host; update() places it each frame. */
export interface Body extends RawTask {
  host: Host;
  R: number;
  a0: number;
  w: number;
  big: boolean;
  x: number;
  y: number;
  ang: number;
  moving: boolean;
  arrive: Arrive | null;
  gone: boolean;
  via: string | null;
  hop?: { c: Curve; u: number };
  bev: Move[];
  /** Its dot's opacity while it fades between suns no curve joins. */
  alpha?: number;
  /** A task in qa: its round, and each lens's state in it. */
  round?: number;
  lensStates?: Record<string, string>;
  /** The machine whose row it is, on that machine's level: its card and panel tell its steps there; none for a Board task. */
  machine?: string;
}
export interface Scene {
  w: number;
  h: number;
  /** The Board's type scale against its 13 px state names: 0.45 of the sun's screen radius, 12 to 20 px. The page's text size multiplies it. */
  labelScale?: number;
  /** One screen pixel of type in sky units at the fitted zoom, the page's text size included: what a label's box is sized by before it draws. */
  px?: number;
  galaxies: Record<string, Galaxy>;
  bEdges: BEdge[];
  tasks: Body[];
  sun: Sun | null;
  entries: BEdge[];
  exits: BEdge[];
  box?: [number, number, number, number];
  sid?: string;
  /** A level of suns below the Board: the In Progress phases, a phase's skills or a machine's states as `galaxies`, drawn as the Board draws its states. */
  suns?: boolean;
  /** The In Progress level's qa sun: the lenses round it, and the round lanes its tasks sit on. */
  lens?: LensRing;
}
/** The qa sun's lenses at even angles on a ring of radius `R` from its centre, and its round lanes' radii, r1 innermost. */
export interface LensRing {
  host: Host;
  R: number;
  names: string[];
  lanes: number[];
}
export interface Ctx {
  S: Sky;
  moves: Moves;
  /** The canvas size the level is laid out for. */
  W: number;
  H: number;
  /** The page clock, in seconds. */
  T: number;
  /** The Board state a machine level opens under; a machine several states open shows only that state's tasks. */
  host?: string;
  /** The phase whose skill a machine level is: only the tasks running it in that phase are drawn. */
  phase?: string;
  /** The value a layout value `v` named `key` shows: the renderer eases it from the value it showed when a snapshot changes it. The layout
   *  computes its targets from the true sizes, so an eased value never moves another's target. */
  ease?: (key: string, v: number) => number;
  /** The page's text size, as a percentage. */
  scale?: number;
  /** A string's width on the canvas at a font size and weight, in the type the names are drawn in; the layout estimates it when absent. */
  measure?: (s: string, px: number, weight?: number) => number;
}

export const bez = (p0: Pt, c: Pt, p1: Pt, t: number): Pt => {
  const u = 1 - t;
  return { x: u * u * p0.x + 2 * u * t * c.x + t * t * p1.x, y: u * u * p0.y + 2 * u * t * c.y + t * t * p1.y };
};
export const curveOf = (a: Pt, b: Pt, bend = 0.15): Curve => {
  const dx = b.x - a.x,
    dy = b.y - a.y;
  return { p0: a, p1: b, c: { x: (a.x + b.x) / 2 - dy * bend, y: (a.y + b.y) / 2 + dx * bend } };
};
export const sample = (e: Curve, n = 26) => Array.from({ length: n + 1 }, (_, i) => bez(e.p0, e.c, e.p1, i / n));
/** The distance from a point to a curve, measured to 40 straight pieces of it. Hover runs it on every path each frame, so it allocates nothing. */
export const curveDist = ({ p0, c, p1 }: Curve, x: number, y: number) => {
  let d = Infinity,
    px = p0.x,
    py = p0.y;
  for (let i = 1; i <= 40; i++) {
    const t = i / 40,
      u = 1 - t,
      qx = u * u * p0.x + 2 * u * t * c.x + t * t * p1.x,
      qy = u * u * p0.y + 2 * u * t * c.y + t * t * p1.y;
    const dx = qx - px,
      dy = qy - py,
      L = dx * dx + dy * dy || 1,
      s = Math.max(0, Math.min(1, ((x - px) * dx + (y - py) * dy) / L));
    d = Math.min(d, Math.hypot(px + s * dx - x, py + s * dy - y));
    px = qx;
    py = qy;
  }
  return d;
};
/** The item nearest the point that lies closer than `band`, the first of equals; null when none does. */
export const nearestWithin = <T>(items: Iterable<T>, dist: (t: T) => number, band: number): T | null => {
  let best: T | null = null,
    bd = band;
  for (const t of items) {
    const d = dist(t);
    if (d < bd) [bd, best] = [d, t];
  }
  return best;
};
/** A text's width when the page has no canvas to measure it on. */
const GUESS_WIDTH = (t: string, px: number) => t.length * (px * 0.56 + 0.6);
export const textW = (s: string, size: number) => s.length * size * 0.56 + 6;

/**
 * Every Board state's sun, on the Board and on its own level: one size, so neither its tasks nor its share of the moves resizes it. On the Board
 * it is the least: each sun grows on its own, in sky units, to hold its name and count at the type size the zoom gives.
 */
export const SUN_R = 34;
/** The share of a sun's radius its text may fill, which is where a terminal state's black-hole shadow ends, and the margin a sun keeps round its text. */
export const SUN_FIT = 0.8;
/** One line of a Board state's text in its sun: `sub` for the count, its size and its centre's offset from the sun's, in `F` units. */
export interface SunLine {
  text: string;
  size: number;
  y: number;
  sub: boolean;
}
/** `n` of `noun`, plural unless it is one. */
export const counted = (n: number, noun: string) => `${n} ${noun}${n === 1 ? "" : "s"}`;
/** A Board state's count line: its tasks, and its lifecycles when it holds any. */
export const tally = (g: { n: number; today?: number; subs: unknown[] }) =>
  `${countText(g.n, g.today)}${g.subs.length ? ` · ${counted(g.subs.length, "lifecycle")}` : ""}`;
/** A task's angle on its orbit at page time `t`: a frozen task holds its slot. */
export const orbitAngle = (k: { a0: number; w: number; frozen?: unknown }, t: number) =>
  k.frozen ? k.a0 : k.a0 + k.w * t;

/** Where a path bending through a point meets `g`'s rim: the point on the rim facing it. */
const rimOf = (g: Pick<Galaxy, "x" | "y" | "edge">) => (c: Pt) => {
  const t = Math.atan2(c.y - g.y, c.x - g.x);
  return { x: g.x + Math.cos(t) * g.edge, y: g.y + Math.sin(t) * g.edge };
};

/** A path between two suns, bent in the frame of their layout positions (u along a to b, v across it), so it rides the suns as they ease and its ends stay on the rims facing the bend.
 *  `bends` is the path the server cleared, whose ends stand outside a full state: rims drawn smaller push the bend out by as much, so the path's middle keeps clear of the states between. */
const bentPath = (
  ease: (key: string, to: number) => number,
  key: string,
  a: Galaxy,
  b: Galaxy,
  ta: Pt,
  tb: Pt,
  [p0, mid, p1]: Pt[],
) => {
  const ra = rimOf({ ...ta, edge: a.edge })(mid),
    rb = rimOf({ ...tb, edge: b.edge })(mid),
    bend = { x: mid.x + (p0.x - ra.x + p1.x - rb.x) / 2, y: mid.y + (p0.y - ra.y + p1.y - rb.y) / 2 };
  const dx0 = tb.x - ta.x,
    dy0 = tb.y - ta.y,
    bx = bend.x - ta.x,
    by = bend.y - ta.y,
    L2 = dx0 ** 2 + dy0 ** 2,
    dx = b.x - a.x,
    dy = b.y - a.y;
  const u = ease(`${key}.u`, (bx * dx0 + by * dy0) / L2),
    v = ease(`${key}.v`, (by * dx0 - bx * dy0) / L2),
    c = { x: a.x + u * dx - v * dy, y: a.y + u * dy + v * dx };
  return { p0: rimOf(a)(c), c, p1: rimOf(b)(c) };
};

/** Each served path's three points by `source>target`, moved with the layout to its place on the sky. */
const bendsBy = (paths: BoardLevel["paths"], ox: number, oy: number) =>
  new Map(paths.map((q) => [`${q.source}>${q.target}`, q.bends.map((p) => ({ x: p.x + ox, y: p.y + oy }))]));

/** How many bodies about `gap` apart a ring of radius R holds. */
const perRing = (R: number, gap: number) => Math.max(6, Math.floor((TAU * R) / gap));
/** The radius of the outermost ring `rings` opens for `n` bodies, found without placing them. */
function outerRing(n: number, r0: number, gap: number, ringGap: number) {
  let R = r0;
  for (let ring = 1, left = n - perRing(R, gap); left > 0; left -= perRing(R, gap)) R = r0 + ring++ * ringGap;
  return R;
}
/** Orbit rings round a host: ring 0 at r0, each further ring ringGap out, bodies about `gap` apart; a ring is added when the last one fills. */
export function rings(n: number, r0: number, gap: number, ringGap: number) {
  const slots: { R: number; a0: number; w: number }[] = [],
    radii: number[] = [];
  let i = 0;
  for (let ring = 0; i < n; ring++) {
    const R = r0 + ring * ringGap,
      per = perRing(R, gap),
      take = Math.min(per, n - i);
    radii.push(R);
    for (let j = 0; j < take; j++, i++)
      slots.push({
        R,
        a0: (j / take) * TAU - Math.PI / 2 + ring * 0.37,
        w: (ring % 2 ? -1 : 1) * (TAU / 240) * (r0 / R),
      });
  }
  return { slots, radii, outer: radii.length ? radii[radii.length - 1] : r0 };
}

/** A Board state's footprint in sky units, at the sun's own size (SUN_R): its tasks ring the sun from task0 to task1, busy or empty. */
const FOOT = { task0: SUN_R + 14, task1: SUN_R + 38 };
/** The phase whose sun the qa lenses circle, the lens ring's radius at the sun's own size, and the gap between round lanes. */
const QA_PHASE = "qa",
  LENS_R = 96,
  LANE_GAP = 13,
  LANES = 3;
/** The least dot and ring gap a Board state's tasks pack to inside its band, in sky units: a fuller state adds rings, never a wider band. */
const LEAST_GAP = 2.5;
/**
 * The dot and ring gaps that hold `n` bodies in rings from r0 out to r1: a fuller body adds rings inside its band, closer together, never past it,
 * and never closer than LEAST_GAP.
 */
function pack(n: number, r0: number, r1: number, gap: number, ringGap: number) {
  for (let g = gap; g >= LEAST_GAP; g -= 0.5)
    for (let m = 1; m < 64; m++) {
      const rg = m > 1 ? Math.min(ringGap, (r1 - r0) / (m - 1)) : ringGap;
      if (rg < LEAST_GAP - 0.01) break;
      if (outerRing(n, r0, g, rg) <= r1 + 0.01) return { gap: g, ringGap: rg };
    }
  return { gap: LEAST_GAP, ringGap: LEAST_GAP };
}
/** The Board's type scale at zoom k: a state's name is 0.45 of its sun's screen radius, 12 to 20 px, against the 13 px it is drawn at. */
export const labelScale = (k: number) => Math.min(20, Math.max(12, 0.45 * SUN_R * k)) / 13;
/**
 * The number of lines to wrap the Board's tiers into, given the zoom each count allows (one line first). The sun is the same size in every
 * line count, so the zoom is what a wrap buys: it wraps only when that is more than 5% larger than the best before it.
 */
export function pickRows(zooms: number[]): number {
  let best = 0,
    rows = 1;
  zooms.forEach((k, i) => {
    if (k > 1.05 * best) {
      best = k;
      rows = i + 1;
    }
  });
  return rows;
}

/**
 * The most a level may zoom for its way-in and way-out names to stand clear of the suns they leave from: a name sits in the room between its
 * sun and the canvas edge, which shrinks with the zoom, while the name's own width grows with the page's text size.
 */
function namesFit(
  lv: ProgressLayout,
  W: number,
  scale: number,
  measure: (s: string, px: number, weight?: number) => number,
): number {
  const half = lv.width / 2;
  return lv.edges.reduce((most, e) => {
    const sun = lv.states.find((q) => q.id === e.phase)!,
      out = e.side === "exit",
      reach = out ? sun.x + sun.R - half : half - (sun.x - sun.R),
      room = W / 2 - (out ? 16 : 12) - 4,
      wide = measure(e.name, (11 * scale) / 100, 300),
      // a name is drawn at the level's label scale, which grows with the zoom between its least and its most
      least = (room - wide * labelScale(0)) / reach,
      largest = (room - wide * labelScale(Infinity)) / reach,
      between = room / (reach + (wide * 0.45 * SUN_R) / 13),
      zoom = Math.max(largest, Math.min(least, between));
    return reach > 0 && zoom > 0 ? Math.min(most, zoom) : most;
  }, Infinity);
}

/** How much larger the next narrower layout must draw to replace the nearest: under 5%, so the change of layout is no visible jump in size. */
const NARROWER_GAIN = 1.047;
/**
 * The server's layout nearest the canvas's shape, at the line count whose zoom best fits the canvas, `most` capping the zoom: the level and its
 * zoom. A canvas narrower than that shape leaves it bound by width, so the next narrower shape takes over once it draws NARROWER_GAIN larger, if
 * it is an ultrawide one too: a 16:9 layout leaves an ultrawide canvas's sides empty.
 */
function fitted<T extends BoardLevel>(
  layouts: T[],
  W: number,
  H: number,
  most: (lv: T) => number = () => Infinity,
): { level: T; zoom: number } | null {
  const shapes = [...new Set(layouts.map((lv) => lv.shape))].sort((a, b) => b - a),
    near = (k: number) => Math.abs(Math.log(k / (W / H))),
    shape = shapes.reduce((a, b) => (near(b) < near(a) ? b : a), shapes[0]);
  const fitAt = (k: number) => {
    const levels = layouts.filter((lv) => lv.shape === k),
      zooms = levels.map((lv) => Math.min((0.94 * W) / lv.width, (0.94 * H) / lv.height, most(lv))),
      i = pickRows(zooms) - 1;
    return levels[i] ? { level: levels[i], zoom: zooms[i] } : null;
  };
  const nearest = fitAt(shape),
    next = shapes[shapes.indexOf(shape) + 1],
    narrower = shape > W / H && next > 16 / 9 ? fitAt(next) : null;
  return nearest && narrower && narrower.zoom > NARROWER_GAIN * nearest.zoom ? narrower : nearest;
}

/** Lay a level out for a W x H canvas. */
export function build(ctx: Ctx, l: Level): Scene {
  const { S, moves, W, H } = ctx,
    ease = ctx.ease ?? ((_key: string, v: number) => v),
    EVENTS = moves.events,
    board = S.board,
    SUBS = S.subs;
  const stateName = (id: string) => board.machine.states.find((s) => s.id === id)?.name || id;
  const scene: Scene = {
    w: 2460,
    h: 1340,
    galaxies: {},
    bEdges: [],
    tasks: [],
    sun: null,
    entries: [],
    exits: [],
  };
  const attach = (list: RawTask[], host: Host, r0: number, gap: number, ringGap: number, big: boolean, speed = 1) => {
    const o = rings(list.length, r0, gap, ringGap);
    list.forEach((a, i) =>
      scene.tasks.push({
        ...a,
        host,
        ...o.slots[i],
        w: o.slots[i].w * speed,
        big,
        x: host.x,
        y: host.y,
        ang: 0,
        moving: false,
        arrive: null,
        gone: false,
        via: null,
        bev: [],
      }),
    );
    host.rings = o.radii;
    return o.outer;
  };
  function buildBoard() {
    // The Board's places come from its machine and its declared main line: the columns it draws when no tiers are configured.
    // Its suns are the snapshot's open lanes beside the starting and terminal States, which the lanes leave out.
    const lanes = S.roles.lanes?.length ? new Set(S.roles.lanes) : null;
    const states = board.machine.states.filter((s) => !lanes || lanes.has(s.id) || entry(s) || s.final),
      transitions = board.machine.transitions;
    const byState: Record<string, RawTask[]> = {};
    // an entry state (the initial one) orbits no task, as each is drawn where it went or tallied; a terminal state orbits those that
    // entered it since local midnight and the day's arrivals there not already in it
    const initial = new Set(states.filter(entry).map((s) => s.id)),
      final = new Set(states.filter((s) => s.final).map((s) => s.id));
    board.agents.forEach((a) => initial.has(a.state) || stale(S, a) || (byState[a.state] ||= []).push(a));
    for (const [sid, list] of Object.entries(S.today))
      if (final.has(sid)) (byState[sid] ||= []).push(...list.filter((t) => !byState[sid]?.some((a) => a.id === t.id)));
    // The server laid the Board out once per machine version at several canvas shapes: the page takes the one that fits its canvas (`fitted`) and
    // places on it.
    const fit = fitted(S.layout, W, H);
    if (!fit) return;
    const { level, zoom } = fit,
      at = new Map(level.states.map((q) => [q.id, q])),
      target = new Map<string, Pt>(),
      sw = (0.94 * W) / zoom;
    // the sky's width eases toward its target, so a canvas changing shape moves the Board smoothly
    const w = ease("sky.w", sw);
    scene.w = w;
    scene.h = Math.round(w / (W / H));
    scene.labelScale = labelScale(zoom);
    scene.px = (ctx.scale ?? 100) / 100 / zoom;
    // the layout sits in the middle of the sky the canvas's shape leaves round it
    const ox = (sw - level.width) / 2,
      oy = (sw * (H / W) - level.height) / 2;
    // the layout's text is in sky units at the largest Admin text size; the page draws it in its own, with the state's live count in place of the one reserved
    const unit = (labelScale(level.zoom) * (SCALE.max / 100)) / level.zoom;
    const textOf = (st: (typeof states)[number], q: BoardPlace): SunLine[] => {
      const parts = tally({
        n: stateCount(S, st.id),
        today: daily(st) ? todayCount(S, st.id) : undefined,
        subs: SUBS[st.id] || [],
      }).split(" \u00b7 ");
      let from = 0;
      return q.lines.map((l) => {
        const n = l.sub ? l.text.split(" \u00b7 ").length : 0,
          text = l.sub ? parts.slice(from, (from += n)).join(" \u00b7 ") : l.text;
        return { text, size: l.size / unit, y: l.y / unit, sub: l.sub };
      });
    };
    for (const st of states) {
      const q = at.get(st.id);
      if (!q) continue;
      const x = ease(`${st.id}.x`, q.x + ox),
        y = ease(`${st.id}.y`, q.y + oy),
        r = ease(`${st.id}.r`, q.r),
        R = ease(`${st.id}.R`, q.R),
        outer = FOOT.task1 + q.r - SUN_R;
      target.set(st.id, { x: q.x + ox, y: q.y + oy });
      const g: Galaxy = {
        id: st.id,
        name: st.name,
        x,
        y,
        r,
        n: stateCount(S, st.id),
        color: BOARD_COLOR[st.id] ?? MUTED,
        final: st.final,
        today: daily(st) ? todayCount(S, st.id) : undefined,
        subs: SUBS[st.id] || [],
        R,
        hangarR: 0,
        visR: 0,
        edge: R,
        text: textOf(st, q),
        loops: [],
      };
      const d = q.r - SUN_R,
        r0 = FOOT.task0 + d,
        here = byState[st.id] || [];
      const fit = pack(here.length, r0, outer, 11, 12),
        ring = here.length ? attach(here, g, r0, fit.gap, fit.ringGap, false) : q.r;
      g.hangarR = ease(`${st.id}.hangarR`, outer + 16);
      g.edge = ease(`${st.id}.edge`, ring + 10);
      g.visR = outer + 7; // a task hopping in orbits on the outer edge
      scene.galaxies[st.id] = g;
    }
    // One path per ordered pair of states, carrying every event between them; the layout holds where each bends.
    const bendsOf = bendsBy(level.paths, ox, oy);
    for (const tr of merged(transitions, S.writers)) {
      const a = scene.galaxies[tr.source],
        b = scene.galaxies[tr.target];
      if (!a || !b) continue;
      if (a === b) {
        a.loops.push(...tr.events);
        continue;
      }
      const key = `${tr.source}>${tr.target}`,
        bends = bendsOf.get(key),
        ta = target.get(a.id)!,
        tb = target.get(b.id)!;
      if (!bends) continue;
      scene.bEdges.push({ ...tr, ...bentPath(ease, key, a, b, ta, tb, bends) });
    }
  }

  // The Review level: the server's sun and lines, its tasks still round the sun (a Review task only waits on its pull request).
  function buildReview(rv: ReviewLevel) {
    scene.h = rv.height;
    scene.w = Math.max(rv.width, Math.round((scene.h * W) / H));
    scene.sid = rv.state;
    const ox = (scene.w - rv.width) / 2,
      n = stateCount(S, rv.state),
      pt = (p: Pt): Pt => ({ x: p.x + ox, y: p.y });
    const sun: Sun = {
      id: rv.state,
      name: stateName(rv.state),
      final: false,
      x: rv.sun.x + ox,
      y: rv.sun.y,
      r: rv.sun.r,
      R: 0,
      n,
      color: BOARD_COLOR[rv.state] ?? MUTED,
      text: rv.sun.lines.map((l) => (l.sub ? { ...l, text: String(n) } : l)),
    };
    scene.sun = sun;
    sun.R = attach(
      board.agents.filter((a) => a.state === rv.state && !stale(S, a)),
      sun,
      sun.r + 12,
      9,
      9,
      false,
      0,
    );
    sun.rim = sun.R + 8;
    // the fit frames the sky at the scale the design draws it, 1:1 on the canvas it was drawn for
    const cx = scene.w / 2,
      cy = scene.h / 2,
      hw = (rv.width / 2) * 0.94,
      hh = (rv.height / 2) * 0.94;
    scene.box = [cx - hw, cy - hh, cx + hw, cy + hh];
    const paths = rv.lines.map((l): BEdge => ({
      source: l.into ? l.state : rv.state,
      target: l.into ? rv.state : l.state,
      event: l.events.join(" · "),
      events: l.events,
      writers: [],
      lab: { name: l.label, x: 0, y: 0, align: l.side < 0 ? "left" : "right" },
      reach: { dock: pt(l.dock), y: l.y, side: l.side, bend: l.bend, into: l.into },
    }));
    scene.entries = paths.filter((p) => p.reach!.into);
    scene.exits = paths.filter((p) => !p.reach!.into);
  }
  // A level of suns below the Board, on the server's layout nearest the canvas: each task round the sun `at` names, or the first one where the level
  // draws none by that name, and the layout's lines between the suns. `seat` places a sun's tasks itself and gives their outermost ring. It returns
  // the layout and how far it sits in from the sky's corner, or null, with nothing drawn, until the layout is read.
  function buildSuns<T extends BoardLevel>(
    layouts: T[],
    tasks: RawTask[],
    at: (a: RawTask) => string | null | undefined,
    {
      most,
      seat,
    }: { most?: (lv: T) => number; seat?: (g: Galaxy, here: RawTask[], d: number) => number | undefined } = {},
  ): { level: T; ox: number; oy: number } | null {
    scene.suns = true;
    const fit = fitted(layouts, W, H, most);
    if (!fit) {
      scene.w = 1000;
      scene.h = Math.round(scene.w / (W / H));
      return null;
    }
    const { level, zoom } = fit,
      sw = (0.94 * W) / zoom,
      w = ease("sky.w", sw),
      by: Record<string, RawTask[]> = Object.fromEntries(level.states.map((q) => [q.id, []]));
    for (const a of tasks) (by[at(a) ?? ""] ?? by[level.states[0].id]).push(a);
    scene.w = w;
    scene.h = Math.round(w / (W / H));
    scene.labelScale = labelScale(zoom);
    scene.px = (ctx.scale ?? 100) / 100 / zoom;
    const ox = (sw - level.width) / 2,
      oy = (sw * (H / W) - level.height) / 2,
      unit = (labelScale(level.zoom) * (SCALE.max / 100)) / level.zoom,
      target = new Map<string, Pt>();
    for (const q of level.states) {
      const x = ease(`${q.id}.x`, q.x + ox),
        y = ease(`${q.id}.y`, q.y + oy),
        r = ease(`${q.id}.r`, q.r),
        R = ease(`${q.id}.R`, q.R),
        d = q.r - SUN_R,
        outer = FOOT.task1 + d,
        here = by[q.id];
      target.set(q.id, { x: q.x + ox, y: q.y + oy });
      // the layout reserves the Board's count lines under the name; a sun here has one count, so the first holds it and the rest stay empty
      let counted = false;
      const text = q.lines.map((l) => ({
        text: l.sub ? (counted ? "" : ((counted = true), countText(here.length))) : l.text,
        size: l.size / unit,
        y: l.y / unit,
        sub: l.sub,
      }));
      const g: Galaxy = {
        id: q.id,
        name: sunName(q),
        x,
        y,
        r,
        n: here.length,
        color: PHASE,
        final: false,
        subs: [],
        R,
        hangarR: 0,
        visR: outer + 7,
        edge: R,
        text,
        loops: [],
      };
      const packed = pack(here.length, FOOT.task0 + d, outer, 11, 12),
        ring =
          seat?.(g, here, d) ??
          (here.length ? attach(here, g, FOOT.task0 + d, packed.gap, packed.ringGap, false) : q.r);
      g.edge = ease(`${q.id}.edge`, ring + 10);
      g.hangarR = ease(`${q.id}.hangarR`, outer + 16);
      scene.galaxies[q.id] = g;
    }
    const bendsOf = bendsBy(level.paths, ox, oy);
    for (const { source: from, target: to, both } of level.paths) {
      const key = `${from}>${to}`,
        a = scene.galaxies[from],
        b = scene.galaxies[to],
        ta = target.get(from),
        tb = target.get(to);
      if (!a || !b || !ta || !tb) continue;
      scene.bEdges.push({
        source: from,
        target: to,
        event: "",
        events: [],
        writers: [],
        both,
        ...bentPath(ease, key, a, b, ta, tb, bendsOf.get(key)!),
      });
    }
    return { level, ox, oy };
  }
  // The In Progress level: the phases of the working state's machine as suns, each working task round the sun of its phase, and the Board states
  // that enter or leave the lane as paths off the edges.
  function buildProgress(sid: string) {
    scene.sid = sid;
    const qaTask = new Map((S.progress?.tasks ?? []).map((t) => [t.id, t])),
      lenses = S.progress?.lenses ?? [];
    // qa: a task sits on the lane of its round (r1 innermost, r3 holding round 3 and beyond), the lenses at even angles round the sun
    const seat = (g: Galaxy, here: RawTask[], d: number) => {
      if (g.id !== QA_PHASE || !lenses.length) return undefined;
      const lanes = Array.from({ length: LANES }, (_, i) => FOOT.task0 + d + i * LANE_GAP),
        onLane = lanes.map(() => [] as RawTask[]);
      for (const a of here) onLane[Math.min(LANES, Math.max(1, qaTask.get(a.id)?.round ?? 1)) - 1].push(a);
      onLane.forEach((list, i) =>
        list.forEach((a, j) => {
          const t = qaTask.get(a.id);
          scene.tasks.push({
            ...a,
            host: g,
            R: lanes[i],
            a0: (j / list.length) * TAU - Math.PI / 2 + i * 0.37,
            w: (i % 2 ? -1 : 1) * (TAU / 240) * (lanes[0] / lanes[i]),
            big: false,
            x: g.x,
            y: g.y,
            ang: 0,
            moving: false,
            arrive: null,
            gone: false,
            via: null,
            bev: [],
            round: t?.round ?? 1,
            lensStates: t?.lenses ?? undefined,
          });
        }),
      );
      g.rings = lanes;
      scene.lens = { host: g, R: LENS_R + d, names: lenses, lanes };
      return lanes[LANES - 1];
    };
    const laid = buildSuns(S.progress?.layout ?? [], working(S), (a) => phaseAt(S, a), {
      most: (lv) => namesFit(lv, W, ctx.scale ?? 100, ctx.measure ?? GUESS_WIDTH),
      seat,
    });
    if (!laid) return;
    const { level, ox, oy } = laid;
    // each way in and out runs from the dock the server gave on its sun to the edge of the canvas, where its name sits
    for (const e of level.edges) {
      const into = e.side === "entry",
        [a, , z] = e.bends,
        dock = into ? z : a,
        end = into ? a : z;
      const events = board.machine.transitions
        .filter((t) => (into ? t.source === e.state && t.target === sid : t.source === sid && t.target === e.state))
        .map((t) => t.event);
      const path: BEdge = {
        source: into ? e.state : sid,
        target: into ? sid : e.state,
        event: events.join(" · "),
        events,
        writers: [],
        lab: { name: e.name, x: 0, y: 0, align: into ? "left" : "right" },
        reach: { dock: { x: dock.x + ox, y: dock.y + oy }, y: end.y + oy, side: into ? -1 : 1, bend: 0, into },
      };
      (into ? scene.entries : scene.exits).push(path);
    }
  }
  /** A phase's skills: each task of the phase round the skill it runs, or round the first sun, No Skill, when it runs none. */
  const buildSkills = (phase: string) =>
    buildSuns(S.suns?.skills[phase] ?? [], drawnOn(S, phase), (a) => a.skill?.name);
  /** A machine's states. A machine the In Progress one links draws the working tasks that run it now, each round the step it is on; any other draws
   *  its own rows, each round the state it is in. */
  const buildSteps = (flow: string, host?: string) => {
    const layout = S.suns?.steps[flow] ?? [];
    const drawn = drawnOn(S, flow, host, ctx.phase);
    if (S.tree.linked?.includes(flow))
      return buildSuns(layout, drawn, (a) => storedOf(a).substate ?? initialOf(S, flow));
    return buildSuns(
      layout,
      drawn.map((a) => ({ ...a, machine: flow })),
      (a) => a.state,
    );
  };
  function buildState(sid: string) {
    if (sid === S.roles.working) return buildProgress(sid);
    if (S.review?.state === sid) return buildReview(S.review);
    const flow = drawnFlow(SUBS, l);
    if (flow && S.flows[flow]) return buildSteps(flow, sid);
    const bevOf = (id: string) => EVENTS.filter((e) => e.machine === "board" && e.task === id);
    // a task in the state or passing through it is drawn once, and on a terminal state a day's arrival there only when it is neither; a starting
    // state draws none
    const st = board.machine.states.find((s) => s.id === sid),
      here = st?.initial
        ? []
        : board.agents.filter(
            (a) => (a.state === sid && !stale(S, a)) || bevOf(a.id).some((e) => e.from === sid || e.to === sid),
          );
    const today = S.today[sid] ?? [],
      list = [...here, ...(st?.final ? today.filter((t) => !here.some((a) => a.id === t.id)) : [])];
    scene.sid = sid;
    scene.h = 820;
    scene.w = Math.max(1000, Math.round((scene.h * W) / H));
    const sun: Sun = {
      id: sid,
      name: stateName(sid),
      final: !!st?.final,
      today: st && daily(st) ? todayCount(S, sid) : undefined,
      x: scene.w / 2,
      y: scene.h / 2,
      r: SUN_R,
      R: 0,
      n: stateCount(S, sid),
      color: BOARD_COLOR[sid] ?? MUTED,
    };
    scene.sun = sun;
    sun.R = attach(list, sun, sun.r + 30, 16, 16, true);
    sun.rim = sun.R + 8;
    scene.box = [sun.x - sun.R - 120, sun.y - sun.R - 120, sun.x + sun.R + 120, sun.y + sun.R + 120];
    // the Board transitions into this state and out of it; edgePaths lays them out to the screen edges once the fit is known
    const tr = merged(
      board.machine.transitions.filter((t) => t.source !== t.target),
      S.writers,
    );
    scene.entries = tr.filter((t) => t.target === sid);
    scene.exits = tr.filter((t) => t.source === sid);
    for (const k of scene.tasks) k.bev = bevOf(k.id);
  }

  if (l.kind === "board") buildBoard();
  else if (l.kind === "state") buildState(l.id);
  else if (l.kind === "phase") buildSkills(l.id);
  else buildSteps(l.flow, ctx.host);
  return scene;
}

/**
 * Lay the Board paths of a state level from the pivot's rim to just past the left
 * and right screen edges at the fit view: entries fan in on the left, exits fan
 * out on the right, ranked the same at both ends so no two cross.
 */
export function edgePaths(scene: Scene, fit: { k: number; x: number }, W: number, stateName: (id: string) => string) {
  // the Review level's paths run from the sun the server docked them on to the visible edge, where their names sit
  const paths = [...scene.entries, ...scene.exits].filter((l) => l.reach);
  for (const l of paths) {
    const { dock, y, side, into, bend } = l.reach!,
      F = 1 / fit.k,
      edge = side < 0 ? (0 - fit.x) * F : (W - fit.x) * F - 10 * F,
      end = { x: edge, y };
    Object.assign(l, into ? curveOf(end, dock, bend) : curveOf(dock, end, bend));
    // the name stands over the line by its arrowhead and by the tails of its own letters, which grow with the type
    const type = (scene.px ?? F) * (scene.labelScale ?? 1);
    l.lab = { ...l.lab!, x: edge + (side < 0 ? 12 : -6) * F, y: y - 4 * F - 4 * type };
  }
  if (paths.length) return;
  const pivot = scene.sun!,
    left = -fit.x / fit.k - 60,
    right = (W - fit.x) / fit.k + 60,
    gap = 120,
    F = 1 / fit.k;
  for (const [list, side] of [
    [scene.entries, -1],
    [scene.exits, 1],
  ] as const)
    list.forEach((l, i) => {
      const n = list.length,
        off = i - (n - 1) / 2,
        a = (side < 0 ? Math.PI : 0) + side * off * 0.2,
        rim = { x: pivot.x + Math.cos(a) * pivot.rim!, y: pivot.y + Math.sin(a) * pivot.rim! };
      const far = { x: side < 0 ? left : right, y: pivot.y + off * gap },
        c = { x: rim.x + side * 420, y: far.y };
      Object.assign(l, side < 0 ? { p0: far, c, p1: rim } : { p0: rim, c, p1: far });
      // the quiet name ("from Ready", "to Review") sits on the path just inside the screen edge
      const name = side < 0 ? `from ${stateName(l.source)}` : `to ${stateName(l.target)}`,
        inX = (textW(name, 10.5) / 2 + 24) * F;
      const pts = sample(l as BEdge & Curve, 80),
        q = side < 0 ? pts.find((p) => p.x >= left + 60 + inX) : pts.findLast((p) => p.x <= right - 60 - inX);
      l.lab = { name, x: (q || rim).x, y: (q || rim).y };
    });
}
