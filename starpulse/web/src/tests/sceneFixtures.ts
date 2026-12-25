import { daily, merge, Moves } from "../render/sky";
import { labelScale } from "../render/scene";
import { ledgerOf } from "./ledgerOf";
import { LIFECYCLE_ROLES } from "./lifecycleRoles";
import type { BoardLevel, Dag, Machine, Snapshot } from "../api";

/** Test fixtures shared by the scene's test files. */
export const dag = (name: string, steps: [string, string[]][] = []): Dag => ({
  name,
  status: "succeeded",
  runId: "r",
  startedOn: "",
  finishedOn: "",
  schedule: [],
  rerun: null,
  startUrl: "",
  steps: steps.map(([n, depends]) => ({
    name: n,
    depends,
    status: "succeeded",
    kind: null,
    precondition: null,
    lock: null,
    last: [],
  })),
});
export const machine = (ids: string[], extra: Partial<Machine> = {}) => {
  const m: Machine = {
    states: ids.map((id, i) => ({ id, name: id, initial: i === 0, final: false })),
    transitions: [],
    ...extra,
  };
  return { ...m, ledger: ledgerOf(m.states, m.transitions) };
};
// The saved design snapshot's Board: ten states and their transitions, in declaration order.
export const SAVED_STATES = [
  "new",
  "ready",
  "blocked",
  "waiting",
  "in_progress",
  "review",
  "needs_attention",
  "done",
  "completed",
  "archived",
];
export const SAVED_TRANSITIONS =
  `new>ready new>blocked new>waiting new>in_progress ready>in_progress ready>blocked ready>waiting ready>archived
  blocked>blocked blocked>ready blocked>in_progress blocked>archived waiting>ready waiting>in_progress waiting>archived in_progress>blocked
  in_progress>in_progress in_progress>review in_progress>done in_progress>needs_attention in_progress>archived review>done review>in_progress
  review>archived needs_attention>ready needs_attention>in_progress needs_attention>archived done>completed`
    .split(/\s+/)
    .map((t) => t.split(">"));
export const savedBoardSky = (W: number, H: number, patch: (snap: Snapshot) => void = () => {}) => {
  const snap: Snapshot = {
    graphs: ["board"],
    flows: [
      {
        name: "board",
        agents: [],
        machine: {
          states: SAVED_STATES.map((id, i) => ({
            id,
            name: id,
            initial: i === 0,
            final: id === "completed" || id === "archived",
          })),
          transitions: SAVED_TRANSITIONS.map(([source, target]) => ({ source, target, event: `${source}_${target}` })),
          mainLine: ["new", "ready", "in_progress", "review", "done"],
          ledger: {},
        },
      },
    ],
    dags: [],
    domains: [],
    settled: {},
    error: null,
    now: 1000,
    roles: { ...LIFECYCLE_ROLES, lanes: [] }, // the scenes draw whatever States their own machine lists
  };
  patch(snap);
  const S = merge(laidOut(snap)),
    moves = new Moves();
  moves.observe(S, 1000);
  return { S, moves, W, H, T: 1000 };
};

/** The Board layout the server would send for a snapshot's board machine, as a test wants it: its states on a grid at the reference canvas and each path bent once, at its middle. */
export const layoutOf = (snap: Snapshot): BoardLevel[] => {
  const m = snap.flows.find((f) => f.name === "board")?.machine;
  if (!m?.states.length) return [];
  const cols = Math.ceil(Math.sqrt(m.states.length * 1.8)),
    rows = Math.ceil(m.states.length / cols),
    width = cols * 380,
    height = Math.round((width * 1080) / 1920);
  const zoom = (0.94 * 1920) / width,
    unit = (labelScale(zoom) * 1.5) / zoom;
  const at = new Map(
    m.states.map((st, i) => [st.id, { x: 190 + (i % cols) * 380, y: ((Math.floor(i / cols) + 0.5) * height) / rows }]),
  );
  const pairs = [...new Set(m.transitions.map((t) => `${t.source}>${t.target}`))].map((k) => k.split(">"));
  const paths = pairs.flatMap(([source, target]) => {
    const a = at.get(source),
      b = at.get(target);
    if (!a || !b || a === b) return [];
    const both = pairs.some(([s, t]) => s === target && t === source),
      bow = both ? (source < target ? 1 : -1) * 0.11 : 0;
    return [
      {
        source,
        target,
        bends: [a, { x: (a.x + b.x) / 2 - (b.y - a.y) * bow, y: (a.y + b.y) / 2 + (b.x - a.x) * bow }, b],
      },
    ];
  });
  const states = m.states.map((st) => {
    const count = [
      "9999",
      ...(daily(st) ? ["9998 today"] : []),
      ...((m.submachines ?? []).some((q) => q.state === st.id) ? ["1 lifecycle"] : []),
    ].join(" \u00b7 ");
    return {
      id: st.id,
      ...at.get(st.id)!,
      r: 34,
      R: 78,
      lines: [
        { text: st.name, size: 13 * unit, y: -7 * unit, sub: false },
        { text: count, size: 11 * unit, y: 7 * unit, sub: true },
      ],
    };
  });
  return [{ lines: rows, shape: 16 / 9, width, height, zoom, states, paths }];
};
/** `snap` with the layout the server would send for its board machine, unless it holds one. */
export const laidOut = (snap: Snapshot): Snapshot => ({ ...snap, layout: snap.layout ?? layoutOf(snap) });
