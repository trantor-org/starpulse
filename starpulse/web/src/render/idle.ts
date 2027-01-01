// The canvas draws only while something moves. A settled Board requests no
// animation frame at all; an input, a snapshot or the tab returning wakes it.

import { FLARE, PULSE, TRAVEL } from "./sky";
import { upper } from "../shared/upper";

export interface FrameLoop {
  /** Draw a frame now-ish, and keep drawing while `animating()` holds. A no-op when a frame is already pending; `urgent` cuts a wait for the pace short. */
  wake(urgent?: boolean): void;
  /** Draw as soon as the caller ends, waiting for no frame, and hold the next one until the browser has shown this draw. */
  now(): void;
  stop(): void;
}

/** How long after the last pointer or key input the canvas still draws at the display's pace with motion off, in ms. */
export const INPUT_MS = 600;
/** With motion off and no recent input, the wait between frames, in ms. */
export const STILL_MS = 1000;
/** A requested frame that runs this long late belongs to a window that painted none meanwhile. */
export const STALL_MS = 3 * STILL_MS;

/** With motion on and a running DAG the only thing moving, the wait between frames, in ms: its pulse needs ~12 fps, not the display's rate. */
export const RUN_MS = 80;

/** The wait before the next frame: none while input is recent, else `RUN_MS` for a running DAG alone, none for other motion, `STILL_MS` with motion off. */
export const framePace = (motion: boolean, sinceInput: number, runsOnly = false): number =>
  sinceInput < INPUT_MS ? 0 : !motion ? STILL_MS : runsOnly ? RUN_MS : 0;

export function frameLoop(opts: {
  draw(now: number): void;
  /** Whether another frame is needed after the one just drawn. */
  animating(): boolean;
  /** Called once each time the loop settles, after its last frame. */
  idle?(): void;
  request?(cb: (now: number) => void): number;
  cancel?(id: number): void;
  /** The wait in ms before each frame is requested; none by default. */
  pace?(): number;
}): FrameLoop {
  const {
    draw,
    animating,
    idle,
    request = (cb) => requestAnimationFrame(cb),
    cancel = (id) => cancelAnimationFrame(id),
    pace = () => 0,
  } = opts;
  let id = 0,
    wait: ReturnType<typeof setTimeout> | undefined,
    stopped = false;
  const schedule = (ms: number) => {
    if (ms <= 0) id = request(step);
    else
      wait = setTimeout(() => {
        wait = undefined;
        id = request(step);
      }, ms);
  };
  const step = (now: number) => {
    id = 0;
    draw(now);
    if (animating()) schedule(pace());
    else idle?.();
  };
  const drop = () => {
    clearTimeout(wait);
    wait = undefined;
    if (id) cancel(id);
    id = 0;
  };
  return {
    wake(urgent = false) {
      if (stopped) return;
      if (urgent && wait !== undefined) {
        clearTimeout(wait);
        wait = undefined;
      }
      if (!id && wait === undefined) schedule(urgent ? 0 : pace());
    },
    now() {
      if (stopped) return;
      drop();
      // a frame asked for outside one runs before the browser paints, so the next draw asks a second one from it
      id = request(() => (id = request(step)));
      queueMicrotask(() => stopped || draw(performance.now()));
    },
    stop() {
      stopped = true;
      drop();
    },
  };
}

/** What can move on its own: the clocks and runs the page reads, and the two transitions the page drives. */
export interface Motion {
  /** Epoch seconds. */
  now: number;
  moves: readonly { at: number }[];
  dags: readonly { status: string; finishedOn: string; phase?: string; stepStatus?: Record<string, string> }[];
  /** A fly-to is easing the view. */
  flying: boolean;
  /** A level transition is running. */
  transitioning: boolean;
  /** A qa lens drawn on the level is running, so its Spinner turns as a running DAG's does. */
  lens?: boolean;
  /** The pointer is on a flow line, whose dashes move while it stays there. */
  onLine?: boolean;
}

/** A move travels, then pulses on arrival; one queued for later counts so it plays when due. */
const MOVE_S = Math.max(TRAVEL + PULSE, FLARE);

// a queued run also puts a job in the `RUNNING` phase and moves nothing, so its steps say whether one runs
const running = (d: Motion["dags"][number]) =>
  upper(d.status) === "RUNNING" ||
  (upper(d.phase) === "RUNNING" && Object.values(d.stepStatus ?? {}).some((s) => upper(s) === "RUNNING"));

/** Motion that needs the display's pace: a task move in flight or queued, a fly-to, a transition, a hovered flow line. */
const driven = (m: Motion) => m.flying || m.transitioning || !!m.onLine || m.moves.some((e) => m.now - e.at < MOVE_S);

/** Whether anything needs the next frame: `driven` motion, a DAG with a run in flight or a running qa lens. */
export const animating = (m: Motion): boolean => driven(m) || !!m.lens || m.dags.some(running);

/** Whether a running DAG is all that moves, so its frames may run at `RUN_MS`. */
export const runsOnly = (m: Motion): boolean => !driven(m) && (!!m.lens || m.dags.some(running));
