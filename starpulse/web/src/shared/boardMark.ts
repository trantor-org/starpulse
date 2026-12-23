import { report, startTelemetry } from "./timings";

/** The User Timing mark for the first frame that shows the Board; `bench/page_latency.py` reads it as the page's first paint. */
export const BOARD_DRAWN = "starpulse:board-drawn";

/** How long a page that has received no board waits before it stops holding back what the Board does not need. */
export const NO_BOARD_MS = 2000;

/** Whether the page has marked its first Board. */
export const drawn = () => performance.getEntriesByName(BOARD_DRAWN).length > 0;

let boardless = false;
/** For a page that opens on a view with no Board: its mark still releases the rest of the page, and times no Board. */
export const noBoard = () => void (boardless = true);

/** Marks the first Board's frame, once per page, and starts what the page sends to a configured collector. */
export function markDrawn() {
  if (drawn()) return;
  performance.mark(BOARD_DRAWN);
  // a page hidden before its Board drew waited to be looked at, not on the draw; only Chromium keeps the history of that
  const hid =
    document.visibilityState === "hidden" ||
    performance.getEntriesByType?.("visibility-state").some((e) => e.name === "hidden");
  if (!boardless && !hid) report("board_drawn", performance.now());
  startTelemetry();
}
