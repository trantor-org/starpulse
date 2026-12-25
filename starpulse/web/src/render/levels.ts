// The page's level stack: Board, then a Board state's lifecycle system, then one
// machine (and a machine's child), or a phase's skills and then one skill's steps.
// Pure: which machines open where, the path to any of them, and where an old URL lands.
import type { BoardPlace, Machine, Snapshot } from "../api";

/** `phase` is the skills of one phase of the In Progress machine; a `machine` is its states as suns, under a phase the steps of one of its skills. */
export type Level =
  { kind: "board" } | { kind: "state"; id: string } | { kind: "phase"; id: string } | { kind: "machine"; flow: string };
export type Path = Level[];
type Links = NonNullable<Machine["submachines"]>;
/** Whether a link opens a skill that runs beside its state: the state's own machine names the exits that end it. */
const isSkill = (link: Links[number]) => !Object.keys(link.exits ?? {}).length;

/** The links of a phase machine, with the skills a phase's own machine opens added at that phase. */
export const phaseLinks = (links: Links, linksOf: (machine: string) => Links): Links =>
  links.flatMap((link) =>
    isSkill(link)
      ? [link]
      : [link, ...linksOf(link.machine).flatMap((under) => (isSkill(under) ? [{ ...under, state: link.state }] : []))],
  );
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
  /** The skills beside each phase of the In Progress machine, by the phase; a phase with none is left out. */
  skills?: Record<string, string[]>;
  /** Every machine a working task runs as a step of the In Progress machine: its phases' machines and their skills. */
  linked?: string[];
  /** The display names of the phases, and of the skills once their screen's layout is read. */
  names?: Record<string, string>;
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
export function tree(snap: Pick<Snapshot, "graphs" | "flows" | "suns">): Tree {
  const board = snap.flows.find((f) => f.name === "board")?.machine;
  const t: Tree = { states: board?.states.map((s) => s.id) ?? [], subs: {}, children: {}, sources: {} };
  for (const f of snap.flows) if (f.machine.source) t.sources![f.name] = f.machine.source;
  const inner = new Set<string>();
  for (const link of board?.submachines ?? []) {
    (t.subs[link.state] ??= []).push(link.machine);
    inner.add(link.machine);
  }
  for (const f of snap.flows)
    for (const link of f.machine.submachines ?? [])
      if (link.parent !== "board") {
        (t.children[f.name] ??= []).push({ state: link.state, machine: link.machine, when: link.when });
        inner.add(link.machine);
      }
  const primary = board?.submachines?.[0]?.state,
    ip = snap.flows.find((f) => f.parent === null)?.name;
  if (primary && ip && t.subs[primary]?.[0] === ip) {
    t.ipState = primary;
    t.chains = Object.fromEntries(snap.flows.flatMap((f) => (f.parent && f.chain ? [[f.name, f.chain]] : [])));
    const machineOf = (name: string) => snap.flows.find((f) => f.name === name)?.machine;
    t.skills = {};
    const links = phaseLinks(machineOf(ip)?.submachines ?? [], (name) => machineOf(name)?.submachines ?? []);
    for (const link of links) if (isSkill(link)) (t.skills[link.state] ??= []).push(link.machine);
    t.linked = [...new Set(links.map((link) => link.machine))];
    t.names = Object.fromEntries([
      ...machineOf(ip)!.states.map((s) => [s.id, s.name]),
      ...Object.values(snap.suns?.skills ?? {}).flatMap(([layout]) => layout.states.map((q) => [q.id, sunName(q)])),
    ]);
  }
  if (primary) for (const g of snap.graphs) if (g !== "board" && g !== "runs" && !inner.has(g)) t.subs[primary].push(g);
  return t;
}

/** A machine task's kicker line on its tooltip and panel; a task on a mapped machine names the third party that moves it. */
export const taskKicker = (flow: string, state: string, source?: string): string =>
  `task · ${flow}${source ? ` · mapped from ${source}` : ""} · ${state}`;

/** The Board state a path runs under, which scopes the tasks a machine level shows; undefined above any state. */
export const hostOf = (path: Path): string | undefined =>
  path.find((l): l is Extract<Level, { kind: "state" }> => l.kind === "state")?.id;

/** The phase whose skills a path runs through; undefined on every level outside a phase's screens. */
export const phaseOf = (path: Path): string | undefined =>
  path.find((l): l is Extract<Level, { kind: "phase" }> => l.kind === "phase")?.id;

/** The level a click on the sun `id` opens from the last level of `path`; null for a sun that opens none: No Skill, a step, a phase with no skills. */
export function opens(t: Tree, path: Path, id: string): Level | null {
  const last = path[path.length - 1];
  if (last.kind === "board") return { kind: "state", id };
  if (last.kind === "state") return last.id === t.ipState && t.skills?.[id] ? { kind: "phase", id } : null;
  if (last.kind === "phase") return t.skills?.[last.id]?.includes(id) ? { kind: "machine", flow: id } : null;
  return null;
}

/**
 * The path down to a machine, or null when no level holds it. A flow several Board states open is one level
 * under each, so `host` picks the (state, flow) pair; without it the first host that opens the flow answers.
 * A phase with skills and a skill are the screens a click on their suns opens, so each has one path.
 */
export function pathTo(t: Tree, flow: string, host?: string): Path | null {
  if (flow === "board" || flow === "runs") return BOARD;
  // the machine on top of its state is the state's own level; a machine entered from it opens one level per machine above it
  const at = t.ipState,
    chain = t.chains?.[flow];
  if (at && (host === undefined || host === at)) {
    const top: Path = [...BOARD, { kind: "state", id: at }],
      phase = Object.keys(t.skills ?? {}).find((p) => t.skills![p].includes(flow));
    if (t.subs[at][0] === flow) return top;
    if (phase) return [...top, { kind: "phase", id: phase }, { kind: "machine", flow }];
    if (chain) {
      const above = chain.at(-1);
      return [
        ...((above && pathTo(t, above, at)) || top),
        t.skills?.[flow] ? { kind: "phase", id: flow } : { kind: "machine", flow },
      ];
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

/** The name `?open=` reopens a machine or phase level by, or null where the name would open another one. */
export const openName = (t: Tree, path: Path): string | null => {
  const last = path[path.length - 1];
  if (last.kind !== "machine" && last.kind !== "phase") return null;
  return same(pathTo(t, levelKey(last)), path) ? levelKey(last) : null;
};

const same = <T extends Path | Level>(a: T | null, b: T) => JSON.stringify(a) === JSON.stringify(b);

/** Whether every level of a path still exists; a cached path can outlive a machine or a Board state. */
function valid(t: Tree, path: Path): boolean {
  if (path[0]?.kind !== "board") return false;
  const last = path[path.length - 1];
  if (last.kind === "machine" && same(pathTo(t, last.flow, hostOf(path)), path)) return true;
  if (phaseOf(path)) return path.every((l, i) => !i || same(opens(t, path.slice(0, i), levelKey(l)), l));
  if (last.kind === "state") return path.length === 2 && t.states.includes(last.id);
  return false;
}

/**
 * Where the page opens. A retired per-graph URL (`/board`, `/runs`,
 * `/flow/<name>`, `/#sec-<name>`) opens the level that draws its graph; the
 * root opens the `machine` the address's query names (`levelParam`), else reopens the
 * path this browser last showed, else the Board.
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
  const named = machine ? pathTo(t, machine) : null;
  if (named && named.length > 1) return named;
  return cached && valid(t, cached) ? cached : BOARD;
}

/** A level's name as the navigator shows it. */
export const levelKey = (l: Level) => (l.kind === "board" ? "board" : l.kind === "machine" ? l.flow : l.id);
/** One name for each path. */
export const pathKey = (p: Path) => p.map(levelKey).join("/");

/** What a task dot's colour and glow say on its tooltip: its model class, and whether it has activity now. */
export const taskTraits = (model: string | undefined, live: boolean): string =>
  ` · ${model === "deep" ? "deep agent" : model === "standard" ? "standard agent" : "other"}${live ? " · activity now" : ""}`;
