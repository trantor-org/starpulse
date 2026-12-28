// The page's first frame does not wait for React. index.html carries the frames the renderer draws into (the canvas, the two
// asides, the crumb, the tip and the panel), so this starts the renderer against them from the entry chunk; the React page, a chunk
// of its own, mounts after that frame and adopts what is held here. A page that opens on another view builds no renderer: a feed holds
// the Board's data for it, and the renderer is built when the Star Map is first selected.
import { apiFetch, inTurn } from "./api/apiFetch";
import { epochResponse } from "./api/instants";
import { READ_TIMEOUT_MS } from "./api/jobReads";
import { AdminStore } from "./features/admin/adminPrefs";
import { BoardKeepStore } from "./features/admin/boardKeep";
import { readSettings, type Settings } from "./features/admin/adminSettings";
import { applyTheme } from "./features/admin/theme/apply";
import { ThemeStore } from "./features/admin/theme/themeStore";
import { linkedTask } from "./features/kanban/kanbanPrefs";
import { DetailCache, readCommentsAhead } from "./features/kanban/taskViewModel";
import { boardFeed, type BoardFeed } from "./render/boardFeed";
import { HudStore } from "./render/hud";
import { loadHudViews } from "./render/hudViews";
import { loadLateFonts } from "./render/fonts";
import { renderer } from "./render/renderer";
import type { Renderer } from "./render/rendererTypes";
import { NO_BOARD_MS, drawn as marked, markDrawn, noBoard, onDrawn, whenDrawn } from "./shared/boardMark";
import { keepBootRead } from "./shared/bootRead";
import { boardView, onPhone, renamedView, retired, shownView, viewOf, type ViewName } from "./shared/nav";

/** What the page adopts from its boot. */
export interface Booted {
  store: HudStore;
  admin: AdminStore;
  board: BoardKeepStore;
  theme: ThemeStore;
  /** The records read ahead, among them the one the address names, which the boot asks for before anything else. */
  records: DetailCache;
  /** The Star Map's renderer; null until the Star Map is first selected, or on a page that opened on another view. */
  renderer: Renderer | null;
  /** The Board's data while there is no renderer: it hands the stream over when the renderer is built. */
  feed: BoardFeed | null;
  /** The renderer, built the first time it is asked for. */
  star(onDrawn?: (level: boolean) => void): Renderer;
  canvas: HTMLCanvasElement;
  tip: HTMLDivElement;
  panel: HTMLDivElement;
}

let held: Booted | null = null;

/** The renderer and stores the boot started, or null on a page that was not booted (a test mounting the page itself). */
export const booted = () => held;

const frameOf = <T extends HTMLElement>(id: string) => document.getElementById(id) as T;

/** Starts the Board and calls `mount` to bring up the React page once the first frame has been marked, or when no board comes.
 *  A page that opens on another view than the Star Map mounts at once and has `preload` fetch that view's chunk, beside the snapshot. */
export function boot(mount: () => void, preload?: (view: ViewName) => void): Booted {
  const canvas = frameOf<HTMLCanvasElement>("c"),
    tip = frameOf<HTMLDivElement>("tip"),
    panel = frameOf<HTMLDivElement>("panel");
  // the built-in theme goes on :root here, before the first paint, then the server's choices as the page carries them
  const admin = new AdminStore(),
    board = new BoardKeepStore(),
    store = new HudStore(),
    theme = new ThemeStore(applyTheme);
  const adopt = (settings: Settings) => {
    admin.adopt(settings);
    board.adopt(settings);
    theme.adopt(settings);
  };
  // the server wrote Admin's display choices into the page, so the first draw does not wait for the settings read, which
  // goes out behind it for what changed since. A page no server filled draws by that read, so it is asked at once.
  const filled = (globalThis as { __boot?: Settings }).__boot;
  // it is one of the load's reads, so it waits its turn behind those the map draws by, and is given up like them
  const readShared = () =>
    void keepBootRead(readSettings(inTurn(apiFetch, AbortSignal.timeout(READ_TIMEOUT_MS)))).then(
      (held) => held && adopt(held),
    );
  if (filled?.prefs) adopt(filled);
  else readShared();
  // a task the address names has its Detail read already, by index.html's head; failing that it is read now, not when its modal mounts
  // behind the snapshot and the page's other fetches
  const records = new DetailCache(),
    linked = linkedTask(location.search);
  const w = globalThis as { __earlyRecord?: { id: string; read: Promise<Response>; comments?: Promise<Response> } };
  const early = w.__earlyRecord;
  delete w.__earlyRecord;
  const thread = early?.id === linked ? early?.comments : undefined;
  if (linked && thread) readCommentsAhead(linked, () => thread.then(epochResponse));
  if (linked) records.readAhead(linked, early?.id === linked ? () => early.read.then(epochResponse) : undefined);
  // the Jobs view was the DAGs view: an old address is rewritten to the new one in place
  const renamed = renamedView(location.search);
  if (renamed !== null) history.replaceState(null, "", `${location.pathname}${renamed}${location.hash}`);
  const mine: Booted = {
    store,
    admin,
    board,
    theme,
    records,
    renderer: null,
    feed: null,
    star: (onDrawn) => build(onDrawn),
    canvas,
    tip,
    panel,
  };
  held = mine;
  const build = (onDrawn?: (level: boolean) => void): Renderer => {
    if (mine.renderer) return mine.renderer;
    // the renderer reads the stream itself from here on
    mine.feed?.stop();
    mine.feed = null;
    const r = (mine.renderer = renderer(canvas, store, { tip, panel }, admin.get, onDrawn, board.keeps, records));
    r.start();
    return r;
  };
  let mounted = false;
  const open = () => {
    if (mounted) return;
    mounted = true;
    // behind the Kanban's first cards: no read is sent ahead of them
    if (filled?.prefs) {
      if (marked()) readShared();
      else void whenDrawn().then(readShared);
    }
    mount();
  };
  // the mark is the page's first paint; the page mounts two frames on, since the first one asked from here runs before
  // the browser has shown the draw
  const drawn = (level: boolean) => {
    markDrawn(level);
    void loadLateFonts(); // Inter 500 and JetBrains: chrome after the board, not on the critical path
    requestAnimationFrame(() => requestAnimationFrame(open));
  };
  const run = () => {
    // a bare address opens the view the Admin chose; one that names a view opens that, and a view that covers the map leaves it undrawn;
    // a phone width has no Star Map, so it opens the Kanban whatever the address or the Admin chose
    const wanted = viewOf(
      location.search,
      retired(location.pathname, location.hash) ? "star-map" : admin.get().opensOn,
    );
    const shown = shownView(wanted, onPhone()),
      star = shown === "star-map";
    if (star) return void build(drawn);
    if (shown !== "kanban") noBoard();
    // no Star Map frame is in the way of another view, so the page, the view's chunk and the card models are asked for before the
    // feed reads: their fetches run beside it, not a round trip behind it
    open();
    preload?.(shown);
    void loadHudViews();
    mine.feed = boardFeed(store, admin.get, board.keeps, shown === "jobs", boardView(shown));
    mine.feed.start();
    for (const el of [canvas, tip, panel, frameOf("crumb")]) el.classList.add("off");
    // The page stays unseen until the first frame is marked, so its empty counts are never painted ahead of the snapshot
    const root = document.getElementById("root"),
      reveal = () => root?.style.removeProperty("visibility");
    root?.style.setProperty("visibility", "hidden");
    const show = () => {
      reveal();
      void loadLateFonts();
    };
    // the Kanban marks its own first frame, once its cards are in it; another view's is the frame after its Board arrives
    if (shown === "kanban") onDrawn(show);
    else {
      const unsubscribe = store.subscribe(() => {
        if (store.get().tree === null) return;
        unsubscribe();
        requestAnimationFrame(() => {
          markDrawn();
          show();
        });
      });
    }
    setTimeout(reveal, NO_BOARD_MS);
  };
  // the view a bare address opens is the Admin's choice, which the server holds: the Star Map is not built, and no read made, until it answers
  const bare =
    new URLSearchParams(location.search).get("view") === null &&
    !retired(location.pathname, location.hash) &&
    !onPhone();
  if (bare) void Promise.race([admin.loaded, new Promise((resolve) => setTimeout(resolve, NO_BOARD_MS))]).then(run);
  else run();
  setTimeout(open, NO_BOARD_MS);
  return mine;
}
