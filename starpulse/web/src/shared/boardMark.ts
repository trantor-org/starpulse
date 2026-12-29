import { collecting, hiddenSinceLoad, report, startTelemetry } from "./timings";

/** The User Timing mark for the first frame that shows the Board. */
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

const waiting = new Set<() => void>();

/** Runs `then` once the first Board is marked, at once when it already is. */
export const onDrawn = (then: () => void) => void (drawn() ? then() : waiting.add(then));

/** Resolves at once when the first Board is marked already, else a task after its mark, so what waits is not in its frame.
 *  A window that draws no frame or gets no Board resolves after `NO_BOARD_MS`. */
export const whenDrawn = () =>
  new Promise<void>((resolve) => {
    if (drawn()) return resolve();
    const done = () => (clearTimeout(limit), waiting.delete(done), void setTimeout(resolve, 0));
    const limit = setTimeout(done, NO_BOARD_MS);
    waiting.add(done);
  });

/** Marks the first Board's frame, once per page, and starts what the page sends to a configured collector. `level`: the
 *  frame shows a level below the Board, so it is that level's first paint too. */
export function markDrawn(level = false) {
  if (drawn()) return;
  performance.mark(BOARD_DRAWN);
  for (const then of [...waiting]) then();
  waiting.clear();
  clearInterval(watch);
  if (!boardless && !hiddenSinceLoad()) {
    const ms = performance.now(),
      framed = { board_framed: unframed ? 0 : 1 };
    report("board_drawn", ms, framed);
    if (level) report("level_paint", ms, framed);
  }
  startTelemetry();
}
