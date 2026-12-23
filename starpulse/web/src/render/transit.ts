// The In Progress level's side machines: a machine is drawn only while a task uses it, as a branch that grows out of its phase's hub ring, takes the
// first free arc and retracts once no task needs it. A task rides the lines: hub, branch, station, and, on the Board too, the curves between suns.
import { hits as overlaps, type Block } from "../features/level/machineLedger";
import { bez, binKey, binPoint, dotR, textW, type Bins, type Body, type Galaxy, type Pt, type Scene } from "./scene";
import { LABEL, MACHINE, MOON, PHASE, rgba, tierColor, type DrawCtx, type Drawing } from "./draw";
import { glideTime } from "./sky";
import { fitLevel } from "./zoom";

/** Where a task sits on its sun's branches: a step of a machine. */
export interface HPlace {
  machine: string;
  steps: string[];
  j: number;
  /** Every state its machine is in at once: a dot rides the station of each. Absent, it is the one step `j`. */
  config?: string[];
  /** The skill its machine runs, when the board's machine config names one; its branch label prints it in place of the machine. */
  skill?: string;
}
/** The stations a task's dots sit on its machine's line: one per state of its configuration, in step order, or the step it is on. */
export function stationOf(h: HPlace): number[] {
  const at = (h.config ?? []).map((s) => h.steps.indexOf(s)).filter((s) => s >= 0);
  return at.length ? [...new Set(at)].sort((a, b) => a - b) : [h.j];
}
type Node = Pt & { k: string };
/** How much a branch's place gives up to fit: nothing (0), a station on a Board curve (1), its line over a name (2), a station on a name (3), a
 *  station or line off the fitted view (4). */
type Loose = 0 | 1 | 2 | 3 | 4;
interface Branch {
  key: string;
  sun: string;
  machine: string;
  /** The skill its machine runs; the label prints it in place of the machine name. */
  skill?: string;
  steps: string[];
  /** The angle its spoke leaves the hub at; its stations run on round from there. */
  th: number;
  /** Which hub lane its stations ride (0 next to the hub, each further one LANE out). */
  lane: number;
  /** How far out it is drawn (0 to 1): from `from` to `to` with `p` on an ease. */
  ext: number;
  /** Where its line last set out from and is growing or tearing down to: out to the furthest station a dot on it has reached. */
  from: number;
  to: number;
  /** How far through growing from `from` to `to` it is, linear in time. */
  p: number;
  alive: boolean;
  seen: number;
  route: Node[];
  st: number[];
  /** Each station's angle: a step apart, or further where the next spot would sit on a Board curve. */
  at: number[];
  /** Placed where no lane in reach was clear of the Board's curves, so its stations may sit on one. */
  loose?: Loose;
  /** The sun's geometry and the Board's curves and hangars the branch's place was last checked against. */
  ok?: string;
  /** Uprooted once to make room for another branch, so it is never uprooted again: two branches cannot keep uprooting each other. */
  moved?: boolean;
  /** Being taken off the sky to be placed afresh: its dots glide back to the hub along the old line, which stays drawn until they are off it, then tears down. */
  leaving?: boolean;
  /** The sky it last found no room in: it stays unplaced, its dots on their orbits, until a branch on its sun or the Board moves. */
  boxed?: string;
}
interface Mem {
  node: string;
  route: Node[];
  bks: string[];
  path: Node[];
  cum: number[];
  t0: number;
  dur: number;
  fade: { x: number; y: number } | null;
  x: number;
  y: number;
  hold: string[];
  /** How far along `path` the dot has ridden: never past the tip of a line still growing. */
  gone: number;
}

const STEP1 = 0.236,
  D1 = 20,
  LANE = 14,
  PAD = 0.06,
  TAIL = 0.25,
  GAP = 0.12,
  CLEAR = 12,
  OFF = 5,
  FADE = 0.35,
  RING = 0.6,
  BOX = 16,
  NUDGE = 0.02;
/** Seconds a branch takes to open in full, and to tear down, each on a smoothstep ease. */
const OPEN = 0.6;
/** Dots a station shows stacked out from it; any further one sits under the last of them, hidden once it arrives, so it never glides out past the branch. */
const STACK = 3;
/** The ring drawn round a hovered or pinned task, in screen px: no name prints inside it. */
export const HOVER_RING = { r: 9, w: 1.6 };
const HALO = Math.ceil(HOVER_RING.r + HOVER_RING.w / 2);
const ease = (u: number) => u * u * (3 - 2 * u);
const TAU = Math.PI * 2;
const branches = new Map<string, Branch>(),
  mems = new Map<string, Mem>();
/** The dots beyond a task's first, drawn this frame: each a copy of its task's body, its own position and id `<task>~<n>`. */
let twins: Body[] = [];
let lastNow = 0,
  loaded = false;

const at = (g: Pt, r: number, a: number, k: string): Node => ({
  k,
  x: g.x + Math.cos(a) * r,
  y: g.y + Math.sin(a) * r,
});
const angle = (g: Pt, p: Pt) => Math.atan2(p.y - g.y, p.x - g.x);
const clash = (a0: number, a1: number, b0: number, b1: number, gap: number) =>
  [-TAU, 0, TAU].some((s) => a0 < b1 + s + gap && b0 + s < a1 + gap);

const rad = (g: Galaxy, lane: number) => g.edge + D1 + lane * LANE;
/** A lane's angle per step: every lane spaces its stations the same distance apart, so an outer lane fits more of them. */
const stepAt = (g: Galaxy, lane: number) => (STEP1 * rad(g, 0)) / rad(g, lane);
type Claim = { lane: number; a0: number; a1: number };
/** The arcs a branch at `th` on `lane` holds: its own run (landing, stations, name) and the lanes its spoke crosses on the way out. */
function claims(th: number, lane: number, angs: number[]): Claim[] {
  const out: Claim[] = [{ lane, a0: th - PAD, a1: angs[angs.length - 1] + TAIL }];
  for (let l = 0; l < lane; l++) out.push({ lane: l, a0: th - PAD, a1: th + PAD });
  return out;
}
const claimed = (b: Branch) => claims(b.th, b.lane, b.at);
const hit = (A: Claim[], B: Claim[]) =>
  A.some((p) => B.some((q) => p.lane === q.lane && clash(p.a0, p.a1, q.a0, q.a1, GAP)));
type Box = { x0: number; y0: number; x1: number; y1: number };
type Spot = { x: number; y: number; align: CanvasTextAlign };
/** Where a step's name prints `R` out from `g` along angle `a`, set to the side the cosine gives. */
function stepSpot(g: Pt, a: number, R: number): Spot {
  const c = Math.cos(a);
  return {
    x: g.x + Math.cos(a) * R,
    y: g.y + Math.sin(a) * R,
    align: c > 0.2 ? "left" : c < -0.2 ? "right" : "center",
  };
}
const inBox = (p: Pt, n: Box, m: number) => p.x > n.x0 - m && p.x < n.x1 + m && p.y > n.y0 - m && p.y < n.y1 + m;
/** Where a branch at `th` on `lane` sits on the sky: its stations, then its spoke out from the hub. A station may not sit on a curve between suns,
 *  nor a spoke leave the hub on or run along one leaving this sun; arcs and spokes may cross them. */
function spots(g: Galaxy, th: number, lane: number, angs: number[]): { st: Pt[]; spoke: Pt[] } {
  const r = rad(g, lane),
    st = angs.map((a) => at(g, r, a, "")),
    spoke: Pt[] = [],
    p = at(g, g.edge, th, ""),
    q = st[0];
  const m = Math.ceil(Math.hypot(q.x - p.x, q.y - p.y) / 4);
  for (let i = 0; i <= m; i++) spoke.push({ x: p.x + ((q.x - p.x) * i) / m, y: p.y + ((q.y - p.y) * i) / m });
  return { st, spoke };
}
/** Whether `p` lies within CLEAR of a sample in `qs`, binned CLEAR square: a spot is checked against the nine bins round it rather than every sample. */
function near(p: Pt, qs: Bins) {
  const i = Math.floor(p.x / CLEAR),
    j = Math.floor(p.y / CLEAR);
  for (let u = -1; u <= 1; u++)
    for (let v = -1; v <= 1; v++)
      for (const q of qs.get(binKey(i + u, j + v)) ?? [])
        if ((p.x - q.x) ** 2 + (p.y - q.y) ** 2 < CLEAR * CLEAR) return true;
  return false;
}
/** The Board's curves sampled within `reach` of `sun`, all of them and those docked at it, and the fitted view; each is worked out once a frame. */
let curves = new Map<string, { all: Bins; docked: Bins; v: ReturnType<typeof fitLevel>; view: Box }>();
function curvesNear(sc: Scene, sun: string, reach: number) {
  const key = `${sun}|${reach}`,
    got = curves.get(key);
  if (got) return got;
  const g = sc.galaxies[sun],
    all: Bins = new Map(),
    docked: Bins = new Map();
  for (const e of sc.bEdges) {
    if (!e.p0 || !e.c || !e.p1) continue;
    const to = e.source === sun || e.target === sun ? [all, docked] : [all];
    for (let i = 0; i <= 64; i++) {
      const q = bez(e.p0, e.c, e.p1, i / 64);
      if (Math.hypot(q.x - g.x, q.y - g.y) >= reach) continue;
      for (const m of to) binPoint(m, q, CLEAR);
    }
  }
  // the sky the fitted view shows: the scene keeps the canvas's shape, so fitting it to its own size frames what the canvas does
  const v = fitLevel(sc, sc.w, sc.h),
    view: Box = {
      x0: -v.x / v.k + BOX,
      y0: -v.y / v.k + BOX,
      x1: (sc.w - v.x) / v.k - BOX,
      y1: (sc.h - v.y) / v.k - BOX,
    };
  const made = { all, docked, v, view };
  curves.set(key, made);
  return made;
}
/** Where `b` may be placed: the lowest lane whose stations stay CLEAR of the Board's curves, whose spoke runs along none leaving this sun, whose
 *  line stays off every printed state and hangar name, and whose arc is clear of the sun's other branches, as near its preferred
 *  angle as it can. */
function fitter(b: Branch, sc: Scene, spare: (o: Branch) => boolean = () => false) {
  const g = sc.galaxies[b.sun];
  const { all, docked, view } = curvesNear(sc, b.sun, rad(g, LANES + 1) + CLEAR);
  // a spoke crossing a curve is near it for a few samples; one running along it, or leaving the hub on top of it, is near for most
  const off = (ps: Pt[]) => ps.some((p) => !inBox(p, view, 0));
  const onCurve = ({ st, spoke }: { st: Pt[]; spoke: Pt[] }) =>
    st.some((p) => near(p, all)) ||
    near(spoke[0], docked) ||
    spoke.filter((p) => near(p, docked)).length * 4 > 3 * CLEAR;
  const named = (p: Pt) => (sc.hangars ?? []).some((n) => inBox(p, n, OFF));
  // the arc between its stations and the spoke out to them stay off every printed name too
  const track = ({ st, spoke }: { st: Pt[]; spoke: Pt[] }, lane: number) => {
    const r = rad(g, lane),
      a0 = angle(g, st[0]),
      a1 = angle(g, st[st.length - 1]),
      d = Math.atan2(Math.sin(a1 - a0), Math.cos(a1 - a0));
    const m = Math.max(Math.ceil((Math.abs(d) * r) / 4), 1);
    return [...Array.from({ length: m + 1 }, (_, i) => at(g, r, a0 + (d * i) / m, "")), ...spoke];
  };
  const others = [...branches.values()]
    .filter((o) => o !== b && o.sun === b.sun && !Number.isNaN(o.th) && !o.leaving && !spare(o))
    .flatMap(claimed);
  // the next station steps on round its lane until it clears every curve, by at most another step: a curve may pass between two stations
  const walk = (th: number, lane: number) => {
    const r = rad(g, lane),
      step = stepAt(g, lane),
      angs = [th];
    for (let s = 1; s < b.steps.length; s++) {
      let a = angs[s - 1] + step;
      for (let n = 0; n < step / NUDGE && near(at(g, r, a, ""), all); n++) a += NUDGE;
      angs.push(a);
    }
    return angs;
  };
  /** The station angles a place at `th` gives and the least it gives up to fit there: it may sit on a Board curve (1), and failing that run its
   *  line over a name (2), set a station on a name (3) and then leave the fitted view (4); null where its arc meets another branch's, or it gives
   *  up more than `most`. */
  const place = (th: number, lane: number, most: Loose = 4): { angs: number[]; loose: Loose } | null => {
    const angs = walk(th, lane);
    if (hit(claims(th, lane, angs), others)) return null;
    const sp = spots(g, th, lane, angs),
      line = track(sp, lane);
    // the costliest give first, so a place that gives up more than `most` is dropped at the first check it fails
    for (const [i, gives] of [
      () => off([...sp.st, ...line]),
      () => sp.st.some(named),
      () => line.some(named),
      () => onCurve(sp),
    ].entries()) {
      const loose = (4 - i) as Loose;
      if (gives()) return loose > most ? null : { angs, loose };
    }
    return { angs, loose: 0 as Loose };
  };
  return place;
}
/** A branch takes one of this many lanes from its first: rather than go further out it crosses a Board curve, then a name; only where none of
 *  them is clear of the sun's other branches does it look up to MORE lanes further out. */
const LANES = 3,
  MORE = 3;
type Place = { th: number; lane: number; at: number[]; loose: Loose };
/** The place nearest `prefer` on `b`'s lanes that gives up least, clear of the sun's branches but those `spare` names. */
function search(b: Branch, sc: Scene, prefer: number, spare?: (o: Branch) => boolean) {
  const place = fitter(b, sc, spare),
    n = 2 * Math.ceil(Math.PI / 0.05);
  let best: Place | undefined;
  for (let lane = 0; lane < LANES + MORE && !(best && lane >= LANES); lane++)
    for (let i = 0; i <= n; i++) {
      const th = prefer + (i % 2 ? 1 : -1) * Math.ceil(i / 2) * 0.05,
        p = place(th, lane, best ? ((best.loose - 1) as Loose) : 4);
      if (p) best = { th, lane, at: p.angs, loose: p.loose };
      if (best && !best.loose) return best;
    }
  return best;
}
/** Places `b` once, as near `prefer` as it fits on its lanes. A branch boxed in by the sun's other branches takes the place it would have without
 *  those never uprooted before, and the ones in its way leave the sky to be placed afresh round it: their dots glide back to the hub first, then their
 *  lines tear down. Where nothing fits it stays unplaced rather than cross another branch. */
function allocate(b: Branch, sc: Scene, prefer: number) {
  let best = search(b, sc, prefer);
  if (!best && (best = search(b, sc, prefer, (o) => !o.moved))) {
    const mine = claims(best.th, best.lane, best.at);
    for (const o of branches.values())
      if (o.sun === b.sun && o !== b && !Number.isNaN(o.th) && !o.leaving && !o.moved && hit(mine, claimed(o)))
        Object.assign(o, { leaving: true, moved: true });
  }
  if (best) Object.assign(b, best, { boxed: undefined });
  else b.boxed = room(sc, b.sun);
}
function ensure(sun: string, h: HPlace): Branch {
  const key = `${sun}|${h.machine}`;
  let b = branches.get(key);
  if (!b)
    branches.set(
      key,
      (b = {
        key,
        sun,
        machine: h.machine,
        steps: h.steps,
        th: NaN,
        lane: 0,
        ext: 0,
        from: 0,
        to: 0,
        p: 0,
        alive: false,
        seen: -1,
        route: [],
        st: [],
        at: [],
      }),
    );
  b.alive = true;
  b.skill = h.skill;
  return b;
}
/** The branch's nodes from the hub out: its stations with samples between them. */
function shape(b: Branch, g: Galaxy) {
  const out: Node[] = [at(g, g.edge, b.th, `${b.key}:h`)],
    st: number[] = [],
    r = rad(g, b.lane),
    A = b.at;
  b.steps.forEach((_, s) => {
    if (s) for (let i = 1; i < 5; i++) out.push(at(g, r, A[s - 1] + ((A[s] - A[s - 1]) * i) / 5, `${b.key}:${s}.${i}`));
    st.push(out.length);
    out.push(at(g, r, A[s], `${b.key}:${s}`));
  });
  b.route = out;
  b.st = st;
}
/** Points along the sun's hub ring from p to q, the short way round. */
function arc(g: Galaxy, p: Pt, q: Pt): Node[] {
  const a = angle(g, p),
    rp = Math.hypot(p.x - g.x, p.y - g.y),
    rq = Math.hypot(q.x - g.x, q.y - g.y);
  let d = angle(g, q) - a;
  d -= TAU * Math.round(d / TAU);
  const m = Math.ceil(Math.abs(d) / 0.1),
    out: Node[] = [];
  for (let i = 1; i < m; i++) out.push(at(g, rp + ((rq - rp) * i) / m, a + (d * i) / m, `arc${i}`));
  return out;
}
function common(a: Node[], b: Node[]) {
  let c = 0;
  while (c < a.length && c < b.length && a[c].k === b[c].k) c++;
  return c;
}
/** The way between two places, on lines only: back down the old branch, round the hub or across the Board's curve, up the new one. */
export function travel(sc: Scene, sa: string, A: Node[], sb: string, B: Node[]): Node[] | null {
  const rev = [...A].reverse();
  if (sa === sb) {
    const c = common(A, B);
    return c ? [...A.slice(c).reverse(), A[c - 1], ...B.slice(c)] : [...rev, ...arc(sc.galaxies[sa], A[0], B[0]), ...B];
  }
  const fw = sc.bEdges.find((e) => e.source === sa && e.target === sb && e.p0),
    bw = fw ? null : sc.bEdges.find((e) => e.source === sb && e.target === sa && e.p0);
  const e = fw ?? bw;
  if (!e) return null;
  const pts = Array.from({ length: 25 }, (_, i) => ({
    k: `e${i}`,
    ...bez(e.p0!, e.c!, e.p1!, fw ? i / 24 : 1 - i / 24),
  }));
  return [...rev, ...arc(sc.galaxies[sa], A[0], pts[0]), ...pts, ...arc(sc.galaxies[sb], pts[24], B[0]), ...B];
}
const lengths = (p: Pt[]) =>
  p.reduce<number[]>((c, q, i) => (c.push(i ? c[i - 1] + Math.hypot(q.x - p[i - 1].x, q.y - p[i - 1].y) : 0), c), []);
function along(p: Pt[], cum: number[], d: number): Pt {
  let i = 1;
  while (i < p.length - 1 && cum[i] < d) i++;
  const s = cum[i] - cum[i - 1],
    u = s ? Math.min(1, Math.max(0, (d - cum[i - 1]) / s)) : 1;
  return { x: p[i - 1].x + (p[i].x - p[i - 1].x) * u, y: p[i - 1].y + (p[i].y - p[i - 1].y) * u };
}
/** Where branch node `k` sits this frame, a `+i` spot stacked OFF per dot out from its station included; undefined off every branch. */
function spot(sc: Scene, nodes: Map<string, Node>, k: string): Node | undefined {
  const [base, i] = k.split("+"),
    s = nodes.get(base);
  if (!s || !i) return s;
  const g = sc.galaxies[base.split("|")[0]],
    l = Math.hypot(s.x - g.x, s.y - g.y) || 1;
  return { k, x: s.x + ((s.x - g.x) / l) * OFF * +i, y: s.y + ((s.y - g.y) / l) * OFF * +i };
}

/** Each branch drawn at least `min` of the way out to where it stops (by default all the way), with its line from the hub to its last station:
 *  what the overlap check measures. */
export const branchLines = (min = 1) =>
  [...branches.values()]
    .filter((b) => b.ext >= min * b.to - 1e-9 && (b.to > 0 || !min) && b.route.length)
    .map((b) => ({
      key: b.key,
      sun: b.sun,
      th: +b.th.toFixed(3),
      lane: b.lane,
      n: b.steps.length,
      loose: b.loose,
      ext: b.ext,
      leaving: b.leaving,
      skill: b.skill,
      pts: b.route,
    }));
/** How far `p` sits from the segment a–b. */
function seg(p: Pt, a: Pt, b: Pt) {
  const dx = b.x - a.x,
    dy = b.y - a.y,
    l = dx * dx + dy * dy,
    u = l ? Math.max(0, Math.min(1, ((p.x - a.x) * dx + (p.y - a.y) * dy) / l)) : 0;
  return Math.hypot(a.x + dx * u - p.x, a.y + dy * u - p.y);
}
/** The stretch of a way from `d0` to `d1` along it, every corner between included: a comet's tail bends with the line it rides. */
function stretch(p: Pt[], cum: number[], d0: number, d1: number): Pt[] {
  return [along(p, cum, d0), ...p.filter((_, i) => cum[i] > d0 && cum[i] < d1), along(p, cum, d1)];
}
/** The stretch of a moving dot's way a comet may ride, `[from, to]` along it: a way out of or into an orbit crosses open space between the sun's ring
 *  and the slot the dot orbits in, where no line is drawn, so the glow starts at the ring and ends there and the dot itself glides the rest. */
function lit(m: Mem): [number, number] {
  const n = m.path.length,
    slot = (p: Node) => p.k.startsWith("orbit:") && !p.k.endsWith(":h");
  return n < 2 ? [0, 0] : [slot(m.path[0]) ? m.cum[1] : 0, slot(m.path[n - 1]) ? m.cum[n - 2] : m.cum[n - 1]];
}
/** How far back along its way a moving dot's comet tail reaches. */
const tailOf = (m: Mem) => Math.min(60, 0.27 * m.cum.at(-1)!) * Math.min(1, m.gone / m.cum.at(-1)! + 0.05);
/** The share of `b`'s line out to its station `s`; none before its first. */
function share(b: Branch, s: number) {
  const cum = lengths(b.route);
  return b.route.length > 1 && s >= 0 ? cum[b.st[s]] / cum.at(-1)! : 0;
}
// how far a branch is out of the leg it is on, 0 to 1: rising to where it stops, falling back to the hub
const full = (b: Branch) => (b.ext > 0 ? Math.min(1, b.ext / Math.max(b.to, b.from)) : 0);
/** Whether a point sits within `tol` of a line drawn this frame: a branch's grown line, a hub ring, a Board curve, or the spur a stacked dot steps out along. */
export function onLines(sc: Scene, tol = 2): (p: Pt) => boolean {
  const lines = [...branches.values()].flatMap((b) => {
    const own = b.route,
      cum = lengths(own),
      reach = b.ext * (cum.at(-1) ?? 0),
      n = cum.filter((c) => c <= reach).length;
    return own.length < 2 ? [] : [[...own.slice(0, n), along(own, cum, reach)]];
  });
  const curves = sc.bEdges
    .filter((e) => e.p0 && e.c && e.p1)
    .map((e) => Array.from({ length: 129 }, (_, i) => bez(e.p0!, e.c!, e.p1!, i / 128)));
  const rings = Object.values(sc.galaxies);
  // the spur a stacked dot steps out along from its station (stacking is its own design) counts as on the line
  const stations = [...branches.values()].flatMap((b) => b.st.map((i) => b.route[i])),
    spur = (p: Pt) => stations.some((s) => Math.hypot(p.x - s.x, p.y - s.y) <= (STACK - 1) * OFF + tol);
  return (p) =>
    spur(p) ||
    [...lines, ...curves].some((l) => l.some((q, i) => i > 0 && seg(p, l[i - 1], q) <= tol)) ||
    rings.some((g) => Math.abs(Math.hypot(p.x - g.x, p.y - g.y) - g.edge) <= tol);
}
/** Each dot on a branch or on its way, bar one stacked out from its station, that sits, or whose comet tail runs, further than `tol` off every
 *  line drawn this frame, as `id@node`: what the ride check counts. */
export function offLine(sc: Scene, tol = 2): string[] {
  const near = onLines(sc, tol);
  return sc.tasks.flatMap((k) => {
    const m = mems.get(k.id);
    const stacked = !k.moving && m?.route.at(-1)!.k.includes("+");
    if (!m || !(k.moving || m.node.includes("#")) || m.fade || stacked) return [];
    const [from, to] = lit(m);
    if (k.moving && (m.gone < from || m.gone > to)) return [];
    const tail =
      k.moving && m.path.length > 1 ? stretch(m.path, m.cum, Math.max(from, m.gone - tailOf(m)), m.gone) : [];
    const mids = tail.slice(1).map((q, i) => ({ x: (q.x + tail[i].x) / 2, y: (q.y + tail[i].y) / 2 }));
    return [k, ...mids].every(near) ? [] : [`${k.id}@${m.node}`];
  });
}
/** The sun's place and size and the Board's curves and hangars, which a branch's place was checked against. */
function layout(sc: Scene, sun: string) {
  const g = sc.galaxies[sun];
  return [sc.bEdges.length, sc.hangars?.length ?? 0, Math.round(g.x), Math.round(g.y), Math.round(g.edge)].join();
}
/** The sky a branch on `sun` is placed in: the sun and the Board round it, and where the sun's other branches sit. */
function room(sc: Scene, sun: string) {
  const placed = [...branches.values()].filter((o) => o.sun === sun && !Number.isNaN(o.th));
  return [layout(sc, sun), ...placed.map((o) => `${o.key}@${o.th.toFixed(2)}:${o.lane}`)].join();
}
/**
 * Read the next frame with tasks on it as a page load: every branch and dot stands where the sky puts it, none grown, torn down or glided from
 * where it stood when frames stopped. A sky the page drew no frame of (a hidden tab, another view or level, a dropped stream) is the current
 * state, not a queue of moves to play.
 */
export function resyncBranches() {
  branches.clear();
  mems.clear();
  twins = [];
  loaded = false;
}
/** Places every task of a level of suns for this frame: on its branch, on its orbit or on its way between them, and grows or retracts the branches; true while anything still animates. */
export function placeBranches(sc: Scene, now: number): boolean {
  const dt = Math.min(0.1, Math.max(0, now - lastNow)),
    tasks = sc.tasks.filter((k) => !k.today && sc.galaxies[(k.host as Galaxy).id] === k.host);
  lastNow = now;
  curves = new Map();
  let busy = false;
  for (const b of branches.values()) b.alive = false;
  const want = new Map<string, { b: Branch; j: number }>(),
    dots: Body[] = [];
  for (const k of tasks) {
    const h = k.h;
    if (!h) continue;
    const b = ensure((k.host as Galaxy).id, h);
    const js = stationOf(h);
    b.seen = Math.max(b.seen, ...js);
    // a task in parallel states has a dot on each station of its configuration: the first is the task's own, the rest are copies of its body
    js.forEach((j, n) => {
      want.set(n ? `${k.id}~${n}` : k.id, { b, j });
      if (n) dots.push(Object.assign(Object.create(k) as Body, { id: `${k.id}~${n}`, big: false }));
    });
  }
  for (const key of [...mems.values()].flatMap((m) => m.hold)) {
    const b = branches.get(key);
    if (b) b.alive = true;
  }
  // a place is kept while it still fits: only once the sun moves or grows, or a curve or name moves onto it, is it checked again, and a branch
  // that no longer fits is placed afresh and grows out again from the hub, its dots with it
  for (const b of branches.values()) {
    if (Number.isNaN(b.th) || b.leaving || !sc.galaxies[b.sun]) continue;
    const ok = layout(sc, b.sun);
    if (b.ok === ok) continue;
    b.ok = ok;
    const fits = fitter(b, sc)(b.th, b.lane, b.loose ?? 0);
    if (fits) b.at = fits.angs;
    else b.leaving = true;
  }
  for (const b of branches.values()) {
    if (!Number.isNaN(b.th) || !sc.galaxies[b.sun] || b.boxed === room(sc, b.sun)) continue;
    const k = tasks.find((t) => want.get(t.id)?.b === b),
      m = k && mems.get(k.id),
      at = m ? angle(sc.galaxies[b.sun], m) : NaN;
    allocate(b, sc, Number.isFinite(at) ? at : -Math.PI / 2);
    b.ok = layout(sc, b.sun);
  }
  // the first frame with tasks on it is the page coming up on work already under way: its branches show as they stand, not grown afresh
  const born = !loaded && tasks.length > 0;
  loaded ||= born;
  for (const b of [...branches.values()]) if (!sc.galaxies[b.sun]) branches.delete(b.key);
  for (const b of branches.values()) shape(b, sc.galaxies[b.sun]);
  // a line leaving the sky still holds its room while it is drawn: a branch placed over it there waits for it to clear before growing on
  const gone = [...branches.values()].filter((o) => o.leaving && o.ext > 0 && !Number.isNaN(o.th));
  const crowded = (b: Branch) => gone.some((o) => o !== b && o.sun === b.sun && hit(claimed(b), claimed(o)));
  // the branches a dot is on, or still gliding off: a line leaving the sky waits for them to clear. A dot bound for a branch that waits on such a
  // line lets go of the lines its way has already passed, or the two would wait on each other
  const toGo = (m: Mem) => {
    const i = m.cum.findIndex((c) => c > m.gone);
    return i < 0 ? [] : m.path.slice(i);
  };
  const passed = (m: Mem, key: string) =>
    m.bks.some((k) => crowded(branches.get(k)!)) && !toGo(m).some((p) => p.k.startsWith(`${key}:`));
  const ridden = new Set([...mems.values()].flatMap((m) => [...m.hold.filter((key) => !passed(m, key)), ...m.bks]));
  for (const b of branches.values()) {
    // a branch grows once it is placed, only out to the furthest station a dot on it has reached, and on to the next as a dot moves there
    const grow = b.alive && !b.leaving && !Number.isNaN(b.th);
    const goal = grow ? (crowded(b) ? b.ext : share(b, b.seen)) : b.leaving && ridden.has(b.key) ? b.ext : 0;
    if (goal !== b.to) Object.assign(b, { from: b.ext, to: goal, p: born ? 1 : 0 });
    else b.p = Math.min(1, b.p + dt / OPEN);
    b.ext = b.p >= 1 ? b.to : b.from + (b.to - b.from) * ease(b.p);
    if (b.leaving && b.ext <= 0 && b.to <= 0)
      Object.assign(b, { leaving: false, th: NaN, ext: 0, from: 0, to: 0, p: 0, ok: undefined });
    // a branch opened on a frame no time has passed since is still wanted, not retracted
    if (b.ext <= 0 && b.to <= 0 && !b.alive) branches.delete(b.key);
    else if (b.p < 1) busy = true;
  }
  // the nodes of each branch's line its growing tip has not reached yet: a dot rides up to the tip and waits there. A line leaving the sky
  // holds no dot: a new shape can put its station past the held tip, and the dot and the line would wait on each other for good
  const ahead = new Set<string>();
  for (const b of branches.values()) {
    if (b.leaving) continue;
    const cum = lengths(b.route),
      reach = b.ext * (cum.at(-1) ?? 0);
    b.route.forEach((p, i) => i && cum[i] > reach + 0.01 && ahead.add(p.k));
  }
  const nodes = new Map([...branches.values()].flatMap((b) => b.route.map((p) => [p.k, p] as const)));
  // a dot's stack index among those on its station, by id
  const stacks = new Map<string, string[]>();
  for (const [id, w] of want) stacks.set(`${w.b.key}#${w.j}`, [...(stacks.get(`${w.b.key}#${w.j}`) ?? []), id].sort());
  const copies = new Set(dots);
  for (const k of [...tasks, ...dots]) {
    const sun = (k.host as Galaxy).id,
      g = sc.galaxies[sun];
    let w = want.get(k.id),
      route: Node[],
      node: string,
      bks: string[];
    // a dot whose place is being placed afresh holds where it is until the place has one; one with no room rides its orbit
    if (w && (w.b.boxed || w.b.leaving)) w = undefined;
    else if (w && !Number.isFinite(w.b.th)) {
      const held = mems.get(k.id);
      if (held) {
        [k.x, k.y, k.moving] = [held.x, held.y, false];
        continue;
      }
      w = undefined;
    }
    // a further dot has no orbit to fall back to: it goes with its station
    if (!w && copies.has(k)) {
      mems.delete(k.id);
      continue;
    }
    if (w) {
      const i = stacks.get(`${w.b.key}#${w.j}`)!.indexOf(k.id);
      route = w.b.route.slice(0, w.b.st[w.j] + 1);
      // a later dot on the same station sits OFF further out from the sun per dot, where its label already steps out to
      if (i) route.push(spot(sc, nodes, `${route.at(-1)!.k}+${Math.min(i, STACK - 1)}`)!);
      node = `${w.b.key}#${w.j}`;
      bks = [w.b.key];
    } else {
      route = [at(g, g.edge, angle(g, k), `orbit:${sun}:h`), { k: `orbit:${sun}:${k.id}`, x: k.x, y: k.y }];
      node = `orbit:${sun}`;
      bks = [];
      // a dot settled on its orbit sits where the Board puts it: only its way in from the hub follows it round, and nothing else is worked out
      const s = mems.get(k.id);
      if (s?.node === node && !s.fade && s.gone >= s.cum.at(-1)!) {
        Object.assign(s, { route, path: [route[1]], cum: [0], gone: 0, x: k.x, y: k.y });
        Object.assign(k, { hop: undefined, moving: false, alpha: 1, arrive: null });
        continue;
      }
    }
    let m = mems.get(k.id);
    // a dot first seen on a branch still growing rides out with its tip
    if (!m)
      mems.set(
        k.id,
        (m = {
          node,
          route,
          bks,
          path: route,
          cum: lengths(route),
          t0: now - 9,
          dur: 0.8,
          fade: null,
          x: route.at(-1)!.x,
          y: route.at(-1)!.y,
          hold: [],
          gone: 0,
        }),
      );
    else if (m.node !== node) {
      const oldSun = m.node.startsWith("orbit:") ? m.node.slice(6) : m.node.split("|")[0],
        p = travel(sc, oldSun, m.route, sun, route);
      // a dot still gliding keeps to the line: it finishes the rest of its way, dropping any stretch the new way would ride straight back
      const mid = p && !m.fade && m.gone < m.cum.at(-1)! && m.path.length > 1,
        next = m.cum.findIndex((c) => c > m!.gone);
      const rest = mid ? m.path.slice(next < 1 ? m.path.length - 1 : next) : [],
        q = p ? [...p] : [];
      while (rest.length >= 2 && q.length >= 2 && rest.at(-2)!.k === q[1].k) {
        rest.pop();
        q.shift();
      }
      const from = m.gone >= m.cum.at(-1)! ? m.route.at(-1)!.k : "cur";
      m.path = p
        ? [{ k: from, x: m.x, y: m.y }, ...rest.slice(0, -1), ...(rest.length ? q : q.slice(1))]
        : [route.at(-1)!];
      m.cum = lengths(m.path);
      m.dur = p ? glideTime(m.cum.at(-1)!) : 2 * FADE;
      m.fade = p ? null : { x: m.x, y: m.y };
      m.t0 = now;
      m.gone = 0;
      m.hold = [...new Set([...(mid ? m.hold : []), ...m.bks])];
      [m.node, m.bks] = [node, bks];
    }
    m.route = route;
    // the way follows its branches as they are laid out afresh, and its end follows the place as its branch grows or its orbit turns
    m.path = m.path.map((p) => spot(sc, nodes, p.k) ?? p);
    m.path[m.path.length - 1] = route.at(-1)!;
    if (m.path.length > 1) m.cum = lengths(m.path);
    // it waits at the first node past it its line has not grown out to: one behind it, on a line tearing down, never draws it back
    const was = m.cum.findIndex((c) => c > m.gone),
      u = Math.min(1, (now - m.t0) / m.dur),
      L = m.cum.at(-1)!;
    const stop = was < 0 ? -1 : m.path.findIndex((p, i) => i >= was && ahead.has(p.k.split("+")[0]));
    m.gone = Math.min(u * L, stop < 0 ? L : m.cum[Math.max(0, stop - 1)]);
    const done = m.fade ? u >= 1 : m.gone >= L;
    let q: Pt = route.at(-1)!,
      alpha = 1;
    if (m.fade) {
      if (u < 0.5) [q, alpha] = [m.fade, 1 - u * 2];
      else alpha = u * 2 - 1;
    } else if (!done && m.path.length > 1) q = along(m.path, m.cum, m.gone);
    if (done) {
      m.hold = [];
      m.fade = null;
    } else busy = true;
    [m.x, m.y] = [q.x, q.y];
    const i = w ? stacks.get(`${w.b.key}#${w.j}`)!.indexOf(k.id) : 0,
      age = (now - m.t0 - m.dur) / RING;
    // the dot rides the branch's lines, never the Board hop's curve the frame set up for it
    k.x = q.x;
    k.y = q.y;
    k.hop = undefined;
    k.moving = !done && !m.fade;
    k.alpha = i >= STACK && done ? 0 : alpha;
    k.arrive =
      w && age >= 0 && age < 1 && now - m.t0 < 9 ? { x: q.x, y: q.y, r: 6, col: MACHINE, age, grow: 18 } : null;
  }
  const ids = new Set([...tasks, ...dots].map((k) => k.id));
  for (const id of [...mems.keys()]) if (!ids.has(id)) mems.delete(id);
  twins = dots.filter((k) => mems.has(k.id));
  return busy;
}

/** Where each dot of task `id` sits: its own, then one for each further state of its machine's configuration. */
export const dotsOf = (id: string): Pt[] =>
  [...mems].filter(([d]) => d === id || d.startsWith(`${id}~`)).map(([, m]) => ({ x: m.x, y: m.y }));

/** The live branches and their stations, each grown branch's skill name and occupied step names, the empty steps' names of the branch the
 *  pointer (`at`) or a hovered dot is on, then the movers' comet
 *  tails, each bending with its line; drawTasks draws the heads. */
export function drawBranches(dc: DrawCtx, d: Drawing, sc: Scene, at: Pt | null) {
  const { cx } = dc,
    lw = 1.1 / Math.max(1, dc.ZS * 0.8),
    suns = new Map<string, number>();
  for (const b of branches.values()) suns.set(b.sun, Math.max(suns.get(b.sun) ?? 0, full(b)));
  for (const [sun, e] of suns) {
    const g = sc.galaxies[sun];
    if (g) d.circle(g.x, g.y, g.edge, rgba(MOON, 0.16 * e), lw);
  }
  const occ = new Map<string, number>();
  for (const m of mems.values()) if (m.node.includes("#")) occ.set(m.node, (occ.get(m.node) ?? 0) + 1);
  const hover = dc.hover?.kind === "task" ? mems.get(dc.hover.o.id)?.bks : undefined,
    reach = 10 / dc.K;
  const labs: { s: string; ts: Spot[]; px: number; rank: number; n: number; a: number; e: number; pin?: Pt }[] = [],
    pins: Pt[] = [];
  // the task dots standing on a station, a step's own station's included: a name prints clear of each and of the ring a hover draws round it, while a dot
  // orbiting or gliding past moves no name
  const heads = [...sc.tasks, ...twins].filter(
    (k) => mems.get(k.id)?.node.includes("#") && !k.moving && !k.gone && k.alpha !== 0,
  );
  for (const b of branches.values()) {
    const g = sc.galaxies[b.sun],
      own = b.route,
      cum = lengths(own),
      tip = b.ext * cum.at(-1)!;
    if (!g || own.length < 2) continue;
    const line = stretch(own, cum, 0, tip);
    cx.strokeStyle = rgba(PHASE, 0.45 * Math.min(1, full(b) * 2));
    cx.lineWidth = lw;
    cx.beginPath();
    line.forEach((p, i) => (i ? cx.lineTo(p.x, p.y) : cx.moveTo(p.x, p.y)));
    cx.stroke();
    // a branch out as far as it goes names its skill and its occupied steps; an empty step's name waits for the pointer on its line or on a dot
    // riding it; one retracting drops its names with its line
    const out = b.alive && b.to > 0 && b.ext >= b.to - 1e-6,
      hot = out && (hover?.includes(b.key) || (at && line.some((p, i) => i && seg(at, line[i - 1], p) <= reach)));
    b.steps.forEach((name, s) => {
      const p = b.route[b.st[s]],
        n = occ.get(`${b.key}#${s}`) ?? 0;
      if (cum[b.st[s]] > tip + 0.01) return;
      if (s <= b.seen) d.dot(p.x, p.y, 2.2 / Math.max(1, dc.ZS * 0.5), rgba(PHASE, 0.85));
      else d.circle(p.x, p.y, 2.2 / Math.max(1, dc.ZS * 0.5), rgba(PHASE, 0.55), lw);
      if (!out) return;
      pins.push(p);
      if (!n && !hot) return;
      // a step's name prints square off its line: outward from an arc, to the side of a spoke, else on the line's far side
      const i = b.st[s],
        u = b.route[Math.min(i + 1, b.route.length - 1)],
        v = b.route[i - 1],
        r = angle(g, p);
      const a = Math.abs(Math.sin(Math.atan2(u.y - v.y, u.x - v.x) - r)) > 0.7 ? r : r + Math.PI / 2;
      labs.push({
        s: name.replace(/_/g, " "),
        ts: Array.from({ length: 13 }, (_, i) => (i * OFF) / 2).flatMap((out) => [
          stepSpot(p, a, d.labPx(5) + out),
          stepSpot(p, a + Math.PI, d.labPx(5) + out),
        ]),
        pin: p,
        px: 9,
        rank: n ? 0 : 2,
        n,
        a,
        e: full(b),
      });
    });
    if (!out) continue;
    // a name centred above or below the sun would sit on its own arc, so it moves a line further out,
    // and where something stands there it steps out past it a line at a time
    const end = line.at(-1)!,
      a = angle(g, end) + 0.12,
      R = Math.hypot(end.x - g.x, end.y - g.y) + (Math.abs(Math.cos(a)) <= 0.2 ? d.labPx(9.5) : 0);
    const ts = [0, 1.5, 3, 4.5].map((n) => stepSpot(g, a, R + n * d.labPx(9.5)));
    labs.push({ s: (b.skill ?? b.machine).replace(/_/g, " "), ts, px: 9.5, rank: 1, n: 0, a, e: full(b) });
  }
  // names print occupied steps first, so each stays by its station, then skill names, which step out past them, then hovered empty steps, each
  // where it clears every name, every station but its own, every sun inside its hub ring and the ring a hover draws round any task on a station; a skill or occupied step with no clear spot takes the one it covers least, so a
  // running branch is never unnamed
  // every name and count printed joins the discs of the station dots and suns, so a later one clears them all
  const solid: (Block | { x: number; y: number; r: number })[] = [
    ...heads.map((k) => ({ x: k.x, y: k.y, r: Math.max(dotR(k), HALO / dc.K) })),
    ...Object.values(sc.galaxies).map((g) => ({ x: g.x, y: g.y, r: g.edge })),
  ];
  for (const l of labs.sort((x, y) => x.rank - y.rank)) {
    const h = d.labPx(l.px),
      w = (textW(l.s, l.px) * h) / l.px;
    const more = l.n > STACK ? `+${l.n - STACK}` : "",
      mh = d.labPx(8),
      mw = (textW(more, 8) * mh) / 8;
    const boxAt = (x: number, y: number, bw: number, bh: number, align: CanvasTextAlign): Block => {
      const x0 = align === "left" ? x : align === "right" ? x - bw : x - bw / 2;
      return { x0, y0: y - bh / 2, x1: x0 + bw, y1: y + bh / 2 };
    };
    const countAt = (t: Spot) => ({ x: t.x + Math.cos(l.a) * h * 4, y: t.y + Math.sin(l.a) * h * 4 });
    // counting stops at `max`, since a spot covering as much as the best one so far is not taken
    const hits = (box: Block, max: number) => {
      let n = 0;
      for (const o of solid) if (overlaps(box, o) && ++n >= max) return n;
      for (const p of pins) if (p !== l.pin && inBox(p, box, h / 4) && ++n >= max) return n;
      return n;
    };
    // a station's stacked count prints with its name, so a spot is clear only where both are, and apart
    const score = (t: Spot, max: number) => {
      const name = boxAt(t.x, t.y, w, h, t.align);
      if (!more) return hits(name, max);
      const c = countAt(t),
        count = boxAt(c.x, c.y, mw, mh, "center");
      return hits(name, max) + hits(count, max) + (overlaps(name, count) ? 1 : 0);
    };
    // at each distance a name may also move a line up or down, before it moves further out, and a name that must print and still has no clear
    // spot moves up to four lines, nearest first; scoring stops at the first clear spot, since this runs every frame
    const far = l.rank < 2 ? [-2, 2, -3, 3, -4, 4] : [],
      line = (o: Spot, n: number) => ({ ...o, y: o.y + n * h });
    function* spots() {
      for (const o of l.ts) for (const n of [0, -1, 1]) yield line(o, n);
      for (const n of far) for (const o of l.ts) yield line(o, n);
    }
    let t = l.ts[0],
      least = Infinity;
    for (const o of spots()) {
      const n = score(o, least);
      if (n < least) [t, least] = [o, n];
      if (!least) break;
    }
    if (least && l.rank >= 2) continue;
    solid.push(boxAt(t.x, t.y, w, h, t.align));
    d.text(l.s, t.x, t.y, h, rgba(LABEL, 0.85 * l.e), t.align, 300);
    if (!more) continue;
    const c = countAt(t);
    solid.push(boxAt(c.x, c.y, mw, mh, "center"));
    d.text(more, c.x, c.y, mh, rgba(LABEL, 0.6 * l.e));
  }
  for (const k of twins) if (k.alpha !== 0) d.dot(k.x, k.y, dotR(k), rgba(tierColor(k.model), 0.8 * (k.alpha ?? 1)));
  for (const k of [...sc.tasks, ...twins]) {
    const m = mems.get(k.id);
    if (!k.moving || !m || m.path.length < 2) continue;
    const head = m.gone,
      tail = tailOf(m),
      col = tierColor(k.model),
      [from, to] = lit(m);
    if (head < from || head > to) continue;
    for (let i = 1; i <= 14; i++) {
      const piece = stretch(
        m.path,
        m.cum,
        Math.max(from, head - tail * (1 - (i - 1) / 14)),
        Math.max(from, head - tail * (1 - i / 14)),
      );
      cx.strokeStyle = rgba(col, (i / 14) * 0.6);
      cx.lineWidth = ((i / 14) * 2.6) / Math.max(1, dc.ZS * 0.8);
      cx.beginPath();
      piece.forEach((p, j) => (j ? cx.lineTo(p.x, p.y) : cx.moveTo(p.x, p.y)));
      cx.stroke();
    }
    const gr = 14 / dc.ZS,
      gl = cx.createRadialGradient(k.x, k.y, 0, k.x, k.y, gr);
    gl.addColorStop(0, rgba(col, 0.7));
    gl.addColorStop(1, rgba(col, 0));
    cx.globalCompositeOperation = "lighter";
    cx.fillStyle = gl;
    cx.beginPath();
    cx.arc(k.x, k.y, gr, 0, TAU);
    cx.fill();
    cx.globalCompositeOperation = "source-over";
  }
}
