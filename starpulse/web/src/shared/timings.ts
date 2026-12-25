// What the page reports to the Grafana Faro collector StarPulse configures (`faro_url`, written into `window.__boot`). With none
// set every call here does nothing, and the SDK, a chunk of its own, is never fetched.

/** The page's own timings, in ms; the web vitals are the SDK's. */
export type Timing =
  "board_drawn" | "view_switch" | "task_modal" | "fly_to" | "level_paint" | "clusters_paint" | "frame_time";
/** `also`: further values of the same sample. */
type Send = (name: Timing, ms: number, also?: Record<string, number>) => void;

const collector = () => (globalThis as { __boot?: { faroUrl?: string } }).__boot?.faroUrl;
/** Whether a configured collector takes what the page reports. */
export const collecting = () => !!collector();
let send: Send | null = null;
const held: Parameters<Send>[] = [];

export function report(...sample: Parameters<Send>) {
  if (!collector()) return;
  if (send) send(...sample);
  else held.push(sample);
}

// a hidden page draws no frame, so a timing that spans one would count time nobody waited
let hidden = -Infinity;
if (typeof document !== "undefined")
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "hidden") hidden = performance.now();
  });

/** Whether the page was hidden since `since`, a `performance.now()`; 0 is the navigation, before this module listened,
 *  whose history only Chromium keeps. */
const hiddenSince = (since: number) =>
  hidden >= since ||
  (since === 0 &&
    (document.visibilityState === "hidden" ||
      !!performance.getEntriesByType?.("visibility-state").some((e) => e.name === "hidden")));

/** Whether a first paint timed from the navigation waited to be looked at, not on the draw. */
export const hiddenSinceLoad = () => hiddenSince(0);

/** Reports `name` at the second frame from now, the one showing the input's result, timed from `since`, the input, or 0,
 *  the navigation; not when the page was hidden in between. */
export function timeToPaint(name: Timing, since = performance.now()) {
  if (!collector()) return;
  requestAnimationFrame(() =>
    requestAnimationFrame(() => {
      if (!hiddenSince(since)) report(name, performance.now() - since);
    }),
  );
}

/** The frame time of the map's moves. `frame` takes the timestamp of each frame of a move, `end` reports the 95th
 *  percentile of the gaps between them, one sample a move, and `drop` forgets a move nobody saw drawn. */
export function moveFrames() {
  let at: number[] = [];
  const drop = () => void (at = []);
  return {
    frame(now: number) {
      if (collector()) at.push(now);
    },
    end() {
      if (at.length > 1 && !hiddenSince(at[0])) {
        const gaps = at.slice(1).map((t, i) => t - at[i]);
        gaps.sort((a, b) => a - b);
        report("frame_time", gaps[Math.ceil(gaps.length * 0.95) - 1]);
      }
      drop();
    },
    drop,
  };
}

/** Hands `to` the reports held so far and every later one. */
export function sendThrough(to: Send) {
  send = to;
  for (const sample of held.splice(0)) to(...sample);
}

/** Loads the SDK and starts sending, on a page whose configuration names a collector. */
export function startTelemetry() {
  const url = collector();
  if (url) void import("./faro").then((faro) => faro.startFaro(url));
}
