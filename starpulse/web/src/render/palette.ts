// The Star Map's colors. Every one is a role or neutral of the chosen theme, read from the :root tokens the theme core writes
// (readTokens); the exports below are live bindings, repainted when `sp:theme` fires, so a draw call that names one always gets the
// theme's current color. Before the first theme is applied (a test, an early paint) the StarPulse pack on Slate stands in.
import { readTokens } from "../features/admin/theme/apply";
import type { Machine, Roles } from "../api";
import { hex, lch, mixLch } from "../features/admin/theme/color";
import { BUILTIN, SLATE, build } from "../features/admin/theme/scheme";
import type { Tokens } from "../features/admin/theme/themeStore";
import { upper } from "../shared/upper";

let fallback: Tokens | null = null;
let held: Tokens | null = null;

/** A theme token's value (`run`, `ink-2`, `agent-text`, ...). */
export function token(name: string): string {
  held ??= { ...(fallback ??= build(BUILTIN.starpulse, SLATE).t), ...readTokens() };
  return held[name];
}

/** Two tokens mixed in OKLCH, `t` of the way from `a` to `b`: a shade between two roles, never a color of its own. */
export const mix = (a: string, b: string, t: number): string => hex(mixLch(lch(token(a)), lch(token(b)), t));

const hooks: (() => void)[] = [];
/** Runs `fn` now and after every theme change, in the order registered. */
export function onTheme(fn: () => void): void {
  hooks.push(fn);
  fn();
}
if (typeof window !== "undefined") {
  window.addEventListener("sp:theme", () => {
    held = null;
    for (const fn of hooks) fn();
  });
}

/** Activity: everything that moves on any level uses this one colour; the colour of a traced path, and of the cue for a hop with no line, is the same. */
export let ACT = "",
  TRACE = "";
/** A hop that is refused or fails. */
export let OFF = "";
/** A phase or a step. */
export let PHASE = "";
/** The pale core of a sun. */
export let CORE = "";
/** A node's printed name, and the grey of its second line. */
export let LABEL = "",
  MUTED = "";
/** A lifecycle machine, and Review's shade toward fail: the agent's violet. */
export let MACHINE = "",
  REVIEW = "";
/** A DAG run's, or a step's, colour by its state. */
export const DAG_COLOR: Record<string, string> = {};
/** A Board state's sun by its id, filled from the types the Board machine declares (boardRoles): no id is known here. */
export const BOARD_COLOR: Record<string, string> = {};
let roles: Roles = {};
let drawn: Pick<Machine["states"][number], "id" | "role">[] = [];

/** A token as the page has it now, read off the document; canvas code uses `token` for the ones a pack writes. */
export const sheetToken = (name: string) =>
  getComputedStyle(document.documentElement).getPropertyValue(`--${name}`).trim();

let ice = "";
/** A frozen task's tint: the page's `--ice`, the same on every theme. */
export const iceTint = () => (ice ||= sheetToken("ice"));

/** An agent is coloured by its model class; a task with none is the other colour. */
export const tierColor = (model = "") =>
  upper(model) === "DEEP" ? token("agent-text") : upper(model) === "STANDARD" ? token("waits") : token("run-text");

onTheme(() => {
  [ACT, TRACE, OFF, PHASE] = [token("run"), token("run"), token("fail"), token("phase")];
  [CORE, LABEL, MUTED] = [token("agent-hi"), token("ink-2"), token("slate")];
  [MACHINE, REVIEW] = [token("agent"), mix("agent", "fail", 0.3)];
  Object.assign(DAG_COLOR, {
    RUNNING: ACT,
    QUEUED: token("ready-text"),
    SUCCEEDED: token("ok"),
    FAILED: token("fail"),
    ABORTED: MUTED,
    SKIPPED: token("muted"),
    NOT_STARTED: token("track"),
  });
  boardRoles();
});

/** Fills BOARD_COLOR by the type each State declares; a theme change repaints the last ones. */
export function boardRoles(next: Roles = roles, states: typeof drawn = drawn): void {
  [roles, drawn] = [next, states];
  const types = {
    INITIAL: MUTED,
    READY: token("ready"),
    WAITING: ACT,
    WORKING: MACHINE,
    REVIEW: REVIEW,
    ATTENTION: token("muted"),
    DONE: token("ok"),
    FINAL: token("faint"),
  };
  for (const id of Object.keys(BOARD_COLOR)) delete BOARD_COLOR[id];
  // two points no State's type says: done rests, so it is drawn final, and verifying is the second working State
  if (roles.done) BOARD_COLOR[roles.done] = types.DONE;
  if (roles.verifying) BOARD_COLOR[roles.verifying] = mix("agent", "ok", 0.55);
  for (const { id, role } of drawn)
    if (role && upper(role) in types) BOARD_COLOR[id] ??= types[upper(role) as keyof typeof types];
}
