// The glides between the suns of a level: a task whose sun changes rides the lines the level draws. It leaves its orbit for its sun's ring, rounds
// the ring to the curve that joins the two suns, crosses it and rounds the other ring to its new orbit, with a comet tail behind it.
import { bez, type Galaxy, type Pt, type Scene } from "./scene";
import { rgba, tierColor, type DrawCtx } from "./draw";
import { glideTime } from "./sky";

/** A point of a dot's way; `slot` marks one off every line, in the open space between a sun's ring and the orbits inside it. */
type Node = Pt & { slot?: boolean };
/** Where a dot stood when last placed, and its way there. */
interface Mem {
  sun: string;
  /** From the sun's ring in to the dot's place on its orbit. */
  route: [Node, Node];
  path: Node[];
  cum: number[];
  t0: number;
  dur: number;
  /** Set while no line joins the two suns: the dot fades out where it stood, then in where it goes. */
  fade: Pt | null;
  x: number;
  y: number;
  /** How far along `path` the dot has ridden. */
  gone: number;
}

const FADE = 0.35,
  TAU = Math.PI * 2;
const mems = new Map<string, Mem>();

const at = (g: Pt, r: number, a: number): Node => ({ x: g.x + Math.cos(a) * r, y: g.y + Math.sin(a) * r });
const angle = (g: Pt, p: Pt) => Math.atan2(p.y - g.y, p.x - g.x);
/** Points along the sun's ring from p to q, the short way round. */
function arc(g: Galaxy, p: Pt, q: Pt): Node[] {
  const a = angle(g, p),
    rp = Math.hypot(p.x - g.x, p.y - g.y),
    rq = Math.hypot(q.x - g.x, q.y - g.y);
  let d = angle(g, q) - a;
  d -= TAU * Math.round(d / TAU);
  const m = Math.ceil(Math.abs(d) / 0.1),
    out: Node[] = [];
  for (let i = 1; i < m; i++) out.push(at(g, rp + ((rq - rp) * i) / m, a + (d * i) / m));
  return out;
}
/** The way from one sun's orbit to another's, on lines only: a line drawn once for a pair is ridden either way. Null where no line joins them. */
function travel(sc: Scene, sa: string, [ringA, slotA]: Mem["route"], sb: string, [ringB, slotB]: Mem["route"]) {
  const fw = sc.bEdges.find((e) => e.source === sa && e.target === sb && e.p0),
    e = fw ?? sc.bEdges.find((q) => q.source === sb && q.target === sa && q.p0);
  if (!e || !sc.galaxies[sa]) return null;
  const pts = Array.from({ length: 25 }, (_, i): Node => bez(e.p0!, e.c!, e.p1!, fw ? i / 24 : 1 - i / 24));
  return [
    slotA,
    ringA,
    ...arc(sc.galaxies[sa], ringA, pts[0]),
    ...pts,
    ...arc(sc.galaxies[sb], pts[24], ringB),
    ringB,
    slotB,
  ];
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
/** The stretch of a way from `d0` to `d1` along it, every corner between included: a comet's tail bends with the line it rides. */
const stretch = (p: Pt[], cum: number[], d0: number, d1: number): Pt[] => [
  along(p, cum, d0),
  ...p.filter((_, i) => cum[i] > d0 && cum[i] < d1),
  along(p, cum, d1),
];
/** The stretch of a moving dot's way its comet may ride, `[from, to]` along it: the glow starts at the ring and ends there, and the dot itself glides
 *  the open space between the ring and its orbit. */
const lit = (m: Mem): [number, number] => [m.path[0].slot ? m.cum[1] : 0, m.cum[m.cum.length - 2]];

/**
 * Read the next frame with tasks on it as a page load: every dot stands where the sky puts it, none glided from where it stood when frames
 * stopped. A sky the page drew no frame of (a hidden tab, another view or level, a dropped stream) is the current state, not a queue of moves to play.
 */
export const resyncDots = () => mems.clear();

/** Places every task of a level of suns for this frame, on its orbit or on its way between two; true while anything still glides. */
export function placeDots(sc: Scene, now: number): boolean {
  const tasks = sc.tasks.filter((k) => !k.today && sc.galaxies[(k.host as Galaxy).id] === k.host),
    ids = new Set(tasks.map((k) => k.id));
  for (const id of [...mems.keys()]) if (!ids.has(id)) mems.delete(id);
  let busy = false;
  for (const k of tasks) {
    const g = k.host as Galaxy,
      slot: Node = { x: k.x, y: k.y, slot: true },
      route: Mem["route"] = [at(g, g.edge, angle(g, k)), slot],
      m = mems.get(k.id);
    k.hop = undefined;
    k.arrive = null;
    // a dot settled on its orbit sits where the level puts it, and only a sun it has just changed to sets it off
    if (!m || (m.sun === g.id && !m.fade && m.gone >= m.cum.at(-1)!)) {
      const rest = { sun: g.id, route, path: [slot], cum: [0], t0: now, dur: 0, fade: null, x: k.x, y: k.y, gone: 0 };
      mems.set(k.id, rest);
      Object.assign(k, { moving: false, alpha: 1 });
      continue;
    }
    if (m.sun !== g.id) {
      const way = travel(sc, m.sun, m.route, g.id, route),
        // a dot still gliding keeps to the line: it finishes its way to the ring it was bound for and sets off again from there
        mid = way && !m.fade && m.gone < m.cum.at(-1)!,
        rest = mid ? m.path.slice(m.cum.findIndex((c) => c > m.gone)).slice(0, -1) : [],
        // off the ring at either end of its way, the dot is in open space and stays unlit
        cur: Node = { x: m.x, y: m.y, slot: !mid || m.gone < lit(m)[0] || m.gone > lit(m)[1] };
      // the ring it was bound for may have moved on since: round the ring from there to where the next way leaves
      const turn = way && rest.length ? arc(sc.galaxies[m.sun], rest[rest.length - 1], way[1]) : [];
      m.path = way ? [cur, ...rest, ...turn, ...way.slice(1)] : [slot];
      m.cum = lengths(m.path);
      Object.assign(m, {
        sun: g.id,
        dur: way ? glideTime(m.cum.at(-1)!) : 2 * FADE,
        fade: way ? null : { x: m.x, y: m.y },
        t0: now,
        gone: 0,
      });
    }
    m.route = route;
    // the way's end follows the dot's place as its orbit turns
    m.path[m.path.length - 1] = slot;
    m.cum = lengths(m.path);
    const u = Math.min(1, (now - m.t0) / m.dur),
      done = u >= 1;
    m.gone = u * m.cum.at(-1)!;
    const q = done ? slot : m.fade ? (u < 0.5 ? m.fade : slot) : along(m.path, m.cum, m.gone);
    Object.assign(k, {
      x: q.x,
      y: q.y,
      moving: !done && !m.fade,
      alpha: done || !m.fade ? 1 : Math.abs(1 - u * 2),
    });
    [m.x, m.y] = [q.x, q.y];
    if (done) m.fade = null;
    else busy = true;
  }
  return busy;
}

/** The gliding dots' comet tails, each bending with its line; drawTasks draws the heads. */
export function drawTails(dc: DrawCtx, sc: Scene) {
  const { cx } = dc;
  for (const k of sc.tasks) {
    const m = mems.get(k.id);
    if (!k.moving || !m || m.path.length < 2) continue;
    const head = m.gone,
      whole = m.cum.at(-1)!,
      tail = Math.min(60, 0.27 * whole) * Math.min(1, head / whole + 0.05),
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
