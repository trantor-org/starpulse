// The page's level stack: Board, then a Board state's lifecycle system, then one
// machine (and a machine's child). In Progress stops at its phases.
// Pure: which machines open where, the path to any of them, and where an old URL lands.
import type { BoardPlace, Snapshot } from "../api";
import { lower, upper } from "../shared/upper";

/** A `machine` is its states as suns. */
export type Level = { kind: "board" } | { kind: "state"; id: string } | { kind: "machine"; flow: string };
export type Path = Level[];
/** A machine that opens under one state of another machine. */
export interface Child {
  state: string;
  machine: string;
  when: string;
}
export interface Tree {
  /** The Board's state ids, in machine order. */
  states: string[];
  /** The lifecycle machines each Board state opens into; the first is the state's own sub-flow. */
  subs: Record<string, string[]>;
  /** The machines that open under a machine's states. */
  children: Record<string, Child[]>;
  /** Each mapped machine's third-party source, by flow name. */
  sources?: Record<string, string>;
  /** The machines above each machine entered from the top one, outermost first, the top machine left out; empty without the server's ties. */
  chains?: Record<string, string[]>;
  /** The Board state whose first machine is the one the server derives the rest from (the In Progress machine), if the snapshot names one. */
  ipState?: string;
  /** The machines a phase of the In Progress machine opens: the In Progress level draws them, so none has a screen of its own. */
  linked?: string[];
  /** The step machines the page draws nowhere, by name. */
  steps?: string[];
}
export const BOARD: Path = [{ kind: "board" }];

/** A sun's name, whole: its layout breaks it into lines, ahead of the count's. */
export const sunName = (sun: Pick<BoardPlace, "lines">) =>
  sun.lines
    .filter((l) => !l.sub)
    .map((l) => l.text)
    .join(" ");

/**
 * Which machines open where, from a Board snapshot. The Board's sub-flows open
 * under their states; every other lifecycle machine is a skill a delivery
 * session runs, so it joins the state of the Board's first sub-flow.
 */
export function tree(snap: Pick<Snapshot, "graphs" | "flows" | "steps">): Tree {
  const board = snap.flows.find((f) => f.name === "board")?.machine;
  const t: Tree = {
    states: board?.states.map((s) => s.id) ?? [],
    subs: {},
    children: {},
    sources: {},
    steps: snap.steps,
  };
  for (const f of snap.flows) if (f.machine.source) t.sources![f.name] = f.machine.source;
  const inner = new Set<string>();
  for (const link of board?.submachines ?? []) {
    (t.subs[link.state] ??= []).push(link.machine);
    inner.add(link.machine);
  }
  for (const f of snap.flows)
    for (const link of f.machine.submachines ?? [])
      if (link.parent !== "board" && !snap.steps?.includes(link.machine)) {
        (t.children[f.name] ??= []).push({ state: link.state, machine: link.machine, when: link.when });
        inner.add(link.machine);
      }
  const primary = board?.submachines?.[0]?.state,
    ip = snap.flows.find((f) => f.parent === null)?.name;
  if (primary && ip && t.subs[primary]?.[0] === ip) {
    t.ipState = primary;
    t.chains = Object.fromEntries(snap.flows.flatMap((f) => (f.parent && f.chain ? [[f.name, f.chain]] : [])));
    t.linked = [...new Set((t.children[ip] ?? []).map((c) => c.machine))];
  }
  if (primary) for (const g of snap.graphs) if (g !== "board" && g !== "runs" && !inner.has(g)) t.subs[primary].push(g);
  return t;
}

/** A machine task's kicker line on its tooltip and panel; a task on a mapped machine names the third party that moves it. */
export const taskKicker = (flow: string, state: string, source?: string): string =>
  `task · ${flow}${source ? ` · mapped from ${source}` : ""} · ${lower(state)}`;

/** The Board state a path runs under, which scopes the tasks a machine level shows; undefined above any state. */
export const hostOf = (path: Path): string | undefined =>
  path.find((l): l is Extract<Level, { kind: "state" }> => l.kind === "state")?.id;

/** The level a click on the sun `id` opens from the last level of `path`: a Board state's; null for a phase or a step, which open none. */
export const opens = (path: Path, id: string): Level | null =>
  path[path.length - 1].kind === "board" ? { kind: "state", id } : null;

/**
 * The path down to a machine, or null when no level holds it. A flow several Board states open is one level
 * under each, so `host` picks the (state, flow) pair; without it the first host that opens the flow answers.
 * A machine a phase of In Progress opens is drawn on the In Progress level.
 */
export function pathTo(t: Tree, flow: string, host?: string): Path | null {
  if (flow === "board" || flow === "runs") return BOARD;
  // the machine on top of its state is the state's own level; a machine entered from it opens one level per machine above it
  const at = t.ipState,
    chain = t.chains?.[flow];
  if (at && (host === undefined || host === at)) {
    const top: Path = [...BOARD, { kind: "state", id: at }];
    if (t.subs[at][0] === flow || t.linked?.includes(flow)) return top;
    if (chain) {
      const above = chain.at(-1);
      return [...((above && pathTo(t, above, at)) || top), { kind: "machine", flow }];
    }
  }
  for (const [state, subs] of Object.entries(t.subs))
    if ((host === undefined || state === host) && subs.includes(flow))
      return [...BOARD, { kind: "state", id: state }, { kind: "machine", flow }];
  for (const [parent, kids] of Object.entries(t.children))
    if (kids.some((c) => c.machine === flow)) {
      const up = pathTo(t, parent, host);
      return up && [...up, { kind: "machine", flow }];
    }
  return null;
}

/** The machine whose states a level draws: a machine level's own, or the first one a Board state opens; null on every other level. */
export const drawnFlow = (subs: Record<string, string[]>, l: Level): string | null =>
  l.kind === "machine" ? l.flow : l.kind === "state" ? (subs[l.id]?.[0] ?? null) : null;

/** The name `?open=` reopens a machine level by, or null where the name would open another one. */
export const openName = (t: Tree, path: Path): string | null => {
  const last = path[path.length - 1];
  if (last.kind !== "machine") return null;
  return same(pathTo(t, last.flow), path) ? last.flow : null;
};

const same = (a: Path | null, b: Path) => JSON.stringify(a) === JSON.stringify(b);

/** Whether every level of a path still exists; a cached path can outlive a machine or a Board state. */
function valid(t: Tree, path: Path): boolean {
  if (path[0]?.kind !== "board") return false;
  const last = path[path.length - 1];
  if (last.kind === "machine" && same(pathTo(t, last.flow, hostOf(path)), path)) return true;
  if (last.kind === "state") return path.length === 2 && t.states.includes(last.id);
  return false;
}

/**
 * Where the page opens. A retired per-graph URL (`/board`, `/runs`,
 * `/flow/<name>`, `/#sec-<name>`) opens the level that draws its graph; the
 * root opens the `machine` the address's query names (`levelParam`), the Board for one
 * no level holds, else reopens the path this browser last showed, else the Board.
 */
export function startPath(
  pathname: string,
  hash: string,
  cached: Path | null,
  t: Tree,
  machine: string | null = null,
): Path {
  // a demo page's address is a file under a folder (`/pr-9/starpulse.html`), never a retired per-graph one
  const name =
    /^\/flow\/([^/]+)$/.exec(pathname)?.[1] ??
    (pathname === "/" || pathname.endsWith(".html") ? /^#sec-(.+)$/.exec(hash)?.[1] : pathname.slice(1));
  if (name) return pathTo(t, decodeURIComponent(name)) ?? BOARD;
  if (machine) return pathTo(t, machine) ?? BOARD;
  return cached && valid(t, cached) ? cached : BOARD;
}

/** A level's name as the navigator shows it. */
export const levelKey = (l: Level) => (l.kind === "board" ? "board" : l.kind === "machine" ? l.flow : l.id);
/** One name for each path. */
export const pathKey = (p: Path) => p.map(levelKey).join("/");

/** What a task dot's colour and glow say on its tooltip: its model class, and whether it has activity now. */
export const taskTraits = (model: string | undefined, live: boolean): string =>
  ` · ${upper(model) === "DEEP" ? "deep agent" : upper(model) === "STANDARD" ? "standard agent" : "other"}${live ? " · activity now" : ""}`;
