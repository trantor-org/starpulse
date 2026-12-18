// What the HUD shows of a sky, written the same way by the Star Map's renderer and by the feed a page without the Star Map runs.
import { keep as reuse } from "../api/same";
import type { Link } from "../api/stream";
import { stamp, clockHm, type ClockMode } from "../shared/clock";
import type { KanbanTask } from "../features/kanban/kanbanModel";
import { pageBuild } from "../api/pageBuild";
import { UPDATING, linkHud } from "./connection";
import { feedOf, heldTasks } from "./feed";
import type { FeedLine, HudState, HudStore } from "./hud";
import { dagData, kanbanDerived, kanbanTasks } from "./hudViews";
import { TRAVEL, countOn, stateCount, type Move, type Sky } from "./sky";

/** What the stream said it is doing and when it last drew data: the note beside the dot is worded from them. */
export interface Linked {
  link: Link;
  /** The clock time of the last data drawn. */
  lastAt: string | null;
  /** Whether a newer page build is waiting for the page to be idle. */
  updating: boolean;
}

/** The stream's link and build handlers: the dot and its note follow the link, and a page build other than the one loaded reloads the page once nobody is using it. */
export function linkHandlers(hud: HudStore, linked: Linked, stopped: () => boolean) {
  let cancelReload: (() => void) | null = null;
  return {
    link(next: Link) {
      linked.link = next;
      hud.set(linkHud(next, linked.lastAt, linked.updating));
    },
    build(id: string) {
      linked.updating = true;
      pageBuild.mark();
      cancelReload?.();
      void import("../api/reload").then(({ reloadWhenIdle }) => {
        if (!stopped() && linked.updating) cancelReload = reloadWhenIdle(id);
      });
      hud.set({ note: UPDATING });
    },
    cancel: () => cancelReload?.(),
  };
}

/** The HUD fields a sky fills, less the level the page shows, which only the Star Map's renderer holds. */
export function composeHud(sky: Sky, clock: ClockMode, { link, lastAt, updating }: Linked): Partial<HudState> {
  const board = sky.board;
  const cards = kanbanTasks?.(sky);
  return {
    tree: sky.tree,
    stats: `live · ${stamp(sky.now, clock)} MST`,
    states: board.machine.states.map((s) => ({ id: s.id, name: s.name, count: stateCount(sky, s.id) })),
    counts: Object.fromEntries(Object.values(sky.flows).map((f) => [f.name, f.name === "board" ? f.agents.length : countOn(sky, f.name)])),
    hostCounts: Object.fromEntries(Object.entries(sky.tree.subs).flatMap(([state, flows]) => flows.map((f) => [`${state}/${f}`, countOn(sky, f, state)]))),
    dags: sky.dags.map((d) => d.name),
    // the jobs sit in the sky once the page has asked for them; the data the Jobs view draws is that sky's, and null until then
    ...(dagData && cards ? { dagData: dagData(sky), jobsRead: sky.jobsRead, cards } : {}),
    pools: sky.pools,
    derived: cards && sky.milestones !== undefined ? kanbanDerived!(cards, sky.roles, sky.milestones) : null,
    milestoneDone: sky.milestoneDone,
    doneCount: sky.roles.done ? stateCount(sky, sky.roles.done) : 0,
    names: Object.fromEntries(board.machine.states.map((s) => [s.id, s.name])),
    types: Object.fromEntries(board.machine.states.map((s) => [s.id, s.role ?? null])),
    roles: sky.roles,
    // the note beside the dot names the time of the Board drawn, so a Board drawn after the link changed (the kept one, drawn after the server was found down) is dated
    ...(link === "live" ? {} : linkHud(link, lastAt, updating)),
  };
}

/** A delta rarely changes what the HUD shows, so only changed fields reach React and an unchanged HUD does not re-render; a field that
 * changed keeps the reference of each part of it that did not (a card by its id), so the views draw what changed and not all they hold. */
export function writeHud(hud: HudStore, next: Partial<HudState>) {
  const now = hud.get() as unknown as Record<string, unknown>;
  const changed = Object.fromEntries(Object.entries(next).map(([k, v]): [string, unknown] => [k, k === "cards" ? reuse(now.cards as KanbanTask[], v as KanbanTask[], (c) => c.id) : reuse(now[k], v)]).filter(([k, v]) => v !== now[k]));
  if (Object.keys(changed).length) hud.set(changed);
}

/** Every session's task the page has seen held, so an exited session's feed lines keep its name. */
const held = new Map<string, string>();

/** Every quarter second: the feed and the navigator's moving machines, written only when they change. */
export function beatHud(hud: HudStore, sky: Sky, events: Move[], now: number, clock: ClockMode, past: Move[] = []) {
  const listed = past.length ? [...past, ...events].sort((a, b) => a.at - b.at) : events; // `past` is listed, never counted as moving
  const feed: FeedLine[] = feedOf(listed, now, heldTasks(sky.board, held)).map((l) => ({ ...l, time: clockHm(l.at, clock) }));
  const moving = [...new Set(events.filter((e) => e.from && e.at <= now && now - e.at < TRAVEL).map((e) => e.machine))].sort();
  const shown = hud.get();
  if (feed.map((f) => f.key + f.at + f.time).join() !== shown.feed.map((f) => f.key + f.at + f.time).join()) hud.set({ feed });
  if (moving.join() !== shown.moving.join()) hud.set({ moving });
}
