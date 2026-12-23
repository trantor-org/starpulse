// The machine ledger's lane: where each row sits under the top and where its states sit in it. Pure layout; the renderer draws it. A row is as
// tall as its meta column or its machine, whichever is taller, plus the band that shows its nesting (machineChain.ts), and a lane with few rows
// stretches them to fill it.
import { chainBand, chainOf, type Chain, type Nest } from "./machineChain";
import { extent, hits, reach, sizes, type Block, type LedgerMachine } from "./machineLedger";
import type { MachineState } from "../../api";

export interface LaneMachine {
  name: string;
  states: MachineState[];
  ledger: LedgerMachine["ledger"];
  /** Tasks on each state. */
  tasks: Record<string, number>;
  /** The machines entered from it, with the state each is entered from. */
  nested?: { state: string; nest: Nest }[];
  /** A phase of the machine on top (not a sub-machine): its row is taller, to give its dots room to glide. */
  phase?: boolean;
}
export interface LaneNode {
  id: string;
  name: string;
  /** Across the lane, by depth along the machine. */
  x: number;
  /** Below (positive) or above the row's main line. */
  oy: number;
  r: number;
  /** How far its orbiting tasks reach from its centre. */
  orbit: number;
  /** Where along the machine it sits, 0 at its first state to 1 at its last. */
  u: number;
  initial: boolean;
  final: boolean;
  n: number;
  /** Its name goes above the line (else below), or beside it when its column holds three or more states. */
  up: boolean;
  beside: boolean;
}
export interface LaneRow {
  name: string;
  /** Down from the top of the lane, and the row's height. */
  y: number;
  h: number;
  /** Down from the row's top to its main line. */
  c: number;
  nodes: LaneNode[];
  /** The band at the row's foot that shows where its nesting is, and its drawing; 0 and null with none entered from it. */
  band: number;
  chain: Chain | null;
}

/** Rows to a page: a lane holding more does not stretch them. */
export const PAGE = 20;
/** How far a lane of few rows stretches them. */
export const STRETCH = 3.2;

export function laneRows(
  machines: LaneMachine[],
  span: { x0: number; x1: number },
  f: { scale: number; laneH: number; total?: number; measure?: (s: string, px: number) => number },
): { rows: LaneRow[]; k: number } {
  const { fs, gs } = sizes(f.scale),
    meta = 12 * fs * 1.4 + 2 * 10 * fs * 1.5;
  // a phase's row is taller than a sub-machine's: its branches stand farther apart, with more padding and meta column
  const rgOf = (m: LaneMachine) => (m.phase ? 38 : 32) * fs,
    padOf = (m: LaneMachine) => (m.phase ? 40 : 26) * fs + 10.5 * fs * 1.3,
    metaOf = (m: LaneMachine) => meta + (m.phase ? 56 : 34) * fs;
  const gl = machines.map((m) => extent(m.states, m.ledger));
  const hOf = (g: (typeof gl)[number], m: LaneMachine) =>
    Math.max(metaOf(m), 2 * padOf(m) + (g.rmax - g.rmin) * rgOf(m));
  const cf = { scale: f.scale, measure: f.measure ?? ((t: string, px: number) => t.length * px * 0.55), x1: span.x1 };
  const xOf = (i: number) => (s: string) =>
    gl[i].cols.length > 1
      ? span.x0 + (machines[i].ledger[s].column / (gl[i].cols.length - 1)) * (span.x1 - span.x0)
      : span.x0;
  const bands = machines.map((m, i) => chainBand(m.nested ?? [], m.ledger, xOf(i), cf));
  const total = gl.reduce((a, g, i) => a + hOf(g, machines[i]) + bands[i], 0),
    k =
      (f.total ?? machines.length) <= PAGE ? Math.max(1, Math.min(STRETCH, (f.laneH * 0.97) / Math.max(1, total))) : 1;
  let y = 0;
  const rows = machines.map((m, i): LaneRow => {
    const g = gl[i],
      rg = rgOf(m),
      hl = hOf(g, m) * k,
      h = hl + bands[i],
      r = (8 + 1.2 * Math.sqrt(Math.max(0, ...Object.values(m.tasks)))) * Math.min(2, k) ** 0.6 * gs;
    const nodes = m.states.map((s, j): LaneNode => {
      const c = m.tasks[s.id] ?? 0;
      return {
        id: s.id,
        name: s.name,
        x: xOf(i)(s.id),
        oy: m.ledger[s.id].row * rg * k,
        r,
        orbit: reach(r, c, f.scale),
        u: m.states.length > 1 ? j / (m.states.length - 1) : 0,
        initial: s.initial,
        final: s.final,
        n: c,
        up: m.ledger[s.id].row < 0 || (m.ledger[s.id].row === 0 && m.ledger[s.id].column % 2 === 1),
        beside: m.ledger[s.id].inColumn >= 3,
      };
    });
    const c = hl / 2 - ((g.rmax + g.rmin) / 2) * rg * k,
      at = new Map(nodes.map((q) => [q.id, { x: q.x, y: c + q.oy, orbit: q.orbit }]));
    const row = {
      name: m.name,
      y,
      h,
      c,
      nodes,
      band: bands[i],
      chain: chainOf(m.nested ?? [], m.ledger, (q) => at.get(q)!, hl, h, cf),
    };
    y += h;
    return row;
  });
  return { rows, k };
}

export interface RowLabel {
  id: string;
  text: string;
  /** The label's box, down from the row's top. */
  x: number;
  y: number;
  w: number;
  h: number;
  px: number;
}
/**
 * Names a row's states: above or below the line, alternating, or beside a state in a column of three or more. A name that would touch another, a
 * state's tasks, the stems and band showing its nesting, or anything in `keepClear` (a DAG star), or leave its row, is left for the tooltip.
 */
export function rowLabels(
  row: LaneRow,
  f: { scale: number; measure: (s: string, px: number) => number; x0: number; x1: number },
  keepClear: { x: number; y: number; r: number }[],
): RowLabel[] {
  const { fs } = sizes(f.scale),
    px = 10.5 * fs,
    h = px * 1.3,
    out: RowLabel[] = [];
  const placed: (Block | { x: number; y: number; r: number })[] = [
    ...row.nodes.map((n) => ({ x: n.x, y: row.c + n.oy, r: n.orbit + 1 })),
    ...(row.chain?.keep ?? []),
    ...keepClear,
  ];
  for (const n of row.nodes) {
    const w = f.measure(n.name, px),
      o = n.orbit + 1,
      ny = row.c + n.oy,
      xx = Math.max(f.x0 - 24 * fs, Math.min(f.x1 - w, n.x - w / 2));
    const side = [
      { x: n.x + o + 8, y: ny - h / 2 },
      { x: n.x - o - 8 - w, y: ny - h / 2 },
    ];
    const vert = (n.up ? [true, false] : [false, true]).map((u) => ({ x: xx, y: u ? ny - o - 1.5 - h : ny + o + 1.5 }));
    for (const c of n.beside ? [...side, ...vert] : vert) {
      const b = { x0: c.x - 6, x1: c.x + w + 6, y0: c.y, y1: c.y + h };
      if (b.y0 < 1 || b.y1 > row.h - 1 || b.x0 < f.x0 - 30 * fs || b.x1 > f.x1 + 8 || placed.some((q) => hits(b, q)))
        continue;
      placed.push(b);
      out.push({ id: n.id, text: n.name, x: c.x, y: c.y, w, h, px });
      break;
    }
  }
  return out;
}

type Pt = { x: number; y: number };
/** A cubic from the state a session leaves to the row's first state. */
export interface Entry {
  p0: Pt;
  c1: Pt;
  c2: Pt;
  p1: Pt;
}
export function entryPath(a: Pt, b: Pt): Entry {
  const dy = b.y - a.y;
  return {
    p0: a,
    c1: { x: a.x, y: a.y + dy * 0.6 },
    c2: { x: b.x - 30, y: b.y - Math.min(40, Math.abs(dy) * 0.3) * Math.sign(dy || 1) },
    p1: b,
  };
}
export function entryAt(e: Entry, t: number): Pt {
  const u = 1 - t;
  return {
    x: u ** 3 * e.p0.x + 3 * u * u * t * e.c1.x + 3 * u * t * t * e.c2.x + t ** 3 * e.p1.x,
    y: u ** 3 * e.p0.y + 3 * u * u * t * e.c1.y + 3 * u * t * t * e.c2.y + t ** 3 * e.p1.y,
  };
}
