// The Board's data for a page that does not draw the Star Map: the stream, the sky it merges to and the HUD's fields and Recent feed, with
// no canvas, no layout and no renderer. The page builds the renderer when the Star Map is selected, and the renderer takes the stream over.
import type { Delta, Snapshot } from "../api";
import { openStream, type BoardView } from "../api/stream";
import type { AdminPrefs } from "../features/admin/adminPrefs";
import { clockHm } from "../shared/clock";
import type { BoardKeeps } from "../shared/boardKeep";
import { beatHud, composeHud, linkHandlers, writeHud, type Linked } from "./hudCompose";
import type { HudStore } from "./hud";
import { loadHudViews } from "./hudViews";
import { Moves, merge, type Sky } from "./sky";
import { staged } from "./staged";

export interface BoardFeed {
  start(): void;
  stop(): void;
  /** The Admin view changed how times are written, or the keep of a Done card: write the HUD again. */
  refresh(): void;
  /** The view whose stored document the stream reads. */
  follow(view: BoardView): void;
  /** The Jobs view is selected: read the jobs and follow them. */
  wantJobs(): void;
}

export function boardFeed(hud: HudStore, prefs: () => AdminPrefs, keeps: () => BoardKeeps, jobs = false, view: BoardView = "kanban"): BoardFeed {
  const moves = new Moves(), publishLater = staged(), linked: Linked = { link: "live", lastAt: null, updating: false };
  let sky: Sky | null = null, snap: Snapshot | null = null, kept = keeps(), skew: number | null = null, stopped = false;
  let stream: ReturnType<typeof openStream> | null = null, beat = 0;
  const now = () => Date.now() / 1000;
  const compose = () => {
    linked.lastAt = clockHm(sky!.now, prefs().clock);
    return composeHud(sky!, prefs().clock, linked);
  };
  const heartbeat = () => sky && beatHud(hud, sky, moves.events, now(), prefs().clock, moves.past);
  const publish = () =>
    publishLater(() => {
      const next = compose();
      return () => writeHud(hud, next);
    });
  function apply(next: Snapshot, kind?: Delta["kind"]) {
    if (kind === "ledgers") return;
    const first = !sky;
    snap = next;
    kept = keeps();
    sky = { ...merge(next), keeps: kept, ledgers: {} };
    moves.observe(sky, now(), skew);
    if (first) void loadHudViews().then(() => !stopped && publish());
    publish();
    heartbeat();
  }
  const notes = linkHandlers(hud, linked, () => stopped);
  const connection = {
    snapshot: apply,
    live: (on: boolean) => on || moves.resync(now()),
    ...notes,
    clock: (offset: number) => void (skew = offset),
  };
  // a hidden tab keeps its stream; on return the moves place everyone where the sky now puts them, replaying nothing missed
  const onVisibility = () => document.hidden || moves.resync(now());
  return {
    start() {
      document.addEventListener("visibilitychange", onVisibility);
      stream = openStream(connection, undefined, undefined, view);
      if (jobs) stream.wantJobs();
      beat = window.setInterval(heartbeat, 250);
    },
    stop() {
      stopped = true;
      publishLater.cancel();
      stream?.close();
      stream = null;
      notes.cancel();
      clearInterval(beat);
      document.removeEventListener("visibilitychange", onVisibility);
    },
    refresh() {
      if (!sky) return;
      if (snap && keeps() !== kept) apply(snap);
      publishLater.cancel();
      writeHud(hud, compose());
      heartbeat();
    },
    follow(next) {
      view = next;
      stream?.view(next);
    },
    wantJobs() {
      jobs = true;
      stream?.wantJobs();
    },
  };
}
