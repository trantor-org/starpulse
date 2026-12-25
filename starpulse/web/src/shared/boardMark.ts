import { collecting, hiddenSinceLoad, report, startTelemetry } from "./timings";

/** The User Timing mark for the first frame that shows the Board; `bench/page_latency.py` reads it as the page's first paint. */
export const BOARD_DRAWN = "starpulse:board-drawn";

/** How long a page that has received no board waits before it stops holding back what the Board does not need. */
export const NO_BOARD_MS = 2000;

/** Whether the page has marked its first Board. */
export const drawn = () => performance.getEntriesByName(BOARD_DRAWN).length > 0;

let boardless = false;
/** For a page that opens on a view with no Board: its mark still releases the rest of the page, and times no Board. */
export const noBoard = () => void (boardless = true);

// A window the browser is not drawing runs its timers but not its frames. A blocked main thread runs one late tick, not many,
// so only a run of ticks with a frame still owed tells the first from a slow draw.
const TICK_MS = 250,
  UNFRAMED_TICKS = 12;
let unframed = false,
  watch: ReturnType<typeof setInterval> | undefined;
if (collecting()) {
  let owed = false,
    missed = 0;
  const tick = () => {
    missed = owed ? missed + 1 : 0;
    if (missed >= UNFRAMED_TICKS) unframed = true;
    if (owed) return;
    owed = true;
    requestAnimationFrame(() => (owed = false));
  };
  tick();
  watch = setInterval(tick, TICK_MS);
}

/** Marks the first Board's frame, once per page, and starts what the page sends to a configured collector. `level`: the
 *  frame shows a level below the Board, so it is that level's first paint too. */
export function markDrawn(level = false) {
  if (drawn()) return;
  performance.mark(BOARD_DRAWN);
  clearInterval(watch);
  if (!boardless && !hiddenSinceLoad()) {
    const ms = performance.now(),
      framed = { board_framed: unframed ? 0 : 1 };
    report("board_drawn", ms, framed);
    if (level) report("level_paint", ms, framed);
  }
  startTelemetry();
}
