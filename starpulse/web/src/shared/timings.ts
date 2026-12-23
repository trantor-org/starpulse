// What the page reports to the Grafana Faro collector StarPulse configures (`faro_url`, written into `window.__boot`). With none
// set every call here does nothing, and the SDK, a chunk of its own, is never fetched.

/** The page's own timings, in ms; the web vitals are the SDK's. */
export type Timing = "board_drawn" | "view_switch" | "task_modal" | "fly_to";
type Send = (name: Timing, ms: number) => void;

const collector = () => (globalThis as { __boot?: { faroUrl?: string } }).__boot?.faroUrl;
let send: Send | null = null;
const held: [Timing, number][] = [];

export function report(name: Timing, ms: number) {
  if (!collector()) return;
  if (send) send(name, ms);
  else held.push([name, ms]);
}

// a hidden page draws no frame, so a timing that spans one would count time nobody waited
let hidden = -Infinity;
if (typeof document !== "undefined")
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "hidden") hidden = performance.now();
  });

/** Reports `name` at the second frame from now, the one showing the input's result, timed from `since`, the input; not
 *  when the page was hidden in between. */
export function timeToPaint(name: Timing, since = performance.now()) {
  if (!collector()) return;
  requestAnimationFrame(() =>
    requestAnimationFrame(() => {
      if (hidden < since) report(name, performance.now() - since);
    }),
  );
}

/** Hands `to` the reports held so far and every later one. */
export function sendThrough(to: Send) {
  send = to;
  for (const [name, ms] of held.splice(0)) to(name, ms);
}

/** Loads the SDK and starts sending, on a page whose configuration names a collector. */
export function startTelemetry() {
  const url = collector();
  if (url) void import("./faro").then((faro) => faro.startFaro(url));
}
