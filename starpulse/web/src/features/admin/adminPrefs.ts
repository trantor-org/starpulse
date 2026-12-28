// The Admin view's display choices, which the server keeps for every device (`prefs` of /api/v1/admin). Font size is one scale that
// every CSS font size multiplies through `--fs` and the renderer applies to its canvas labels; Motion, Opens on, Kanban cards and Clock
// follow it.
import { apiFetch } from "../../api/apiFetch";
import type { ClockMode } from "../../shared/clock";
import type { ViewName } from "../../shared/nav";
import { readSettings, writeSettings, type Saved, type Settings } from "./adminSettings";
import { upper } from "../../shared/upper";

/** The font size range in percent; the slider steps by `step` and the tick buttons jump to `ticks`. */
export const SCALE = { min: 85, max: 150, step: 5, def: 100, ticks: [85, 100, 115, 130, 150] } as const;

export type Density = "comfortable" | "compact";
/** The views a bare address can open. */
export type OpensOn = Exclude<ViewName, "admin">;

export interface AdminPrefs {
  /** The font size in percent of the design size. */
  scale: number;
  /** Off stills CSS animation and transitions and slows the Star Map's frame loop. */
  motion: boolean;
  /** The view an address with no `view` parameter opens. */
  opensOn: OpensOn;
  density: Density;
  clock: ClockMode;
}
export const ADMIN_DEFAULTS: AdminPrefs = {
  scale: SCALE.def,
  motion: true,
  opensOn: "star-map",
  density: "comfortable",
  clock: "24",
};
export type StyleRoot = {
  style: { setProperty(name: string, value: string): void };
  classList: { toggle(name: string, force?: boolean): unknown };
};

/** `v` when it is one of `allowed`, else `fallback`. */
const oneOf = <T extends string>(v: unknown, allowed: readonly T[], fallback: T): T =>
  allowed.find((a) => upper(a) === upper(v as string)) ?? fallback;

/** `v` as a legal scale: a number held to the range and snapped to a step, anything else 100. */
export function clampScale(v: unknown): number {
  if (typeof v !== "number" || !Number.isFinite(v)) return SCALE.def;
  const snapped = Math.round(v / SCALE.step) * SCALE.step;
  return Math.min(SCALE.max, Math.max(SCALE.min, snapped));
}

/** What the server kept; absent, unreadable or unknown values give the defaults. */
export function loadAdmin(raw: unknown): AdminPrefs {
  const r = typeof raw === "object" && raw !== null ? (raw as Record<string, unknown>) : {};
  return {
    scale: clampScale(r.scale),
    motion: typeof r.motion === "boolean" ? r.motion : ADMIN_DEFAULTS.motion,
    opensOn: oneOf(r.opensOn, ["star-map", "kanban"], ADMIN_DEFAULTS.opensOn),
    density: oneOf(r.density, ["comfortable", "compact"], ADMIN_DEFAULTS.density),
    clock: oneOf(r.clock, ["24", "12"], ADMIN_DEFAULTS.clock),
  };
}

/** Publish the scale as `--fs`, the factor style.css multiplies every font size by. */
export const applyScale = (scale: number, root: StyleRoot): void =>
  root.style.setProperty("--fs", String(+(scale / 100).toFixed(2)));

/** Publish the motion choice as the `still` class, which style.css reads to stop every animation and transition. */
export const applyMotion = (motion: boolean, root: StyleRoot): void => void root.classList.toggle("still", !motion);

/** A canvas label's font size: fixed on screen whatever the zoom `k`, and scaled with the page's text. */
export const labelPx = (size: number, k: number, scale: number): number => (size * scale) / 100 / k;

export class AdminStore {
  private prefs: AdminPrefs = ADMIN_DEFAULTS;
  private outcome: Saved = { kind: "idle" };
  private listeners = new Set<() => void>();
  private loadedIn!: () => void;
  /** Settles when the server's choices have been adopted, so the page can open the view they name. */
  readonly loaded = new Promise<void>((resolve) => (this.loadedIn = resolve));

  /** Starts on the defaults; `adopt` brings the server's choices in once they arrive. */
  constructor(
    private root: StyleRoot = document.documentElement,
    private fetcher: typeof apiFetch = apiFetch,
  ) {
    this.show(this.prefs);
  }

  get = () => this.prefs;
  /** How the last change ended. */
  saved = () => this.outcome;
  subscribe = (fn: () => void) => {
    this.listeners.add(fn);
    return () => this.listeners.delete(fn);
  };
  adopt(settings: Settings) {
    this.set(loadAdmin(settings.prefs), false);
    this.loadedIn();
  }
  private async keep(patch: Settings) {
    this.outcome = await writeSettings(this.fetcher, patch);
    if (this.outcome.kind === "refused") {
      const held = await readSettings(this.fetcher);
      if (held) this.set(loadAdmin(held.prefs), false);
    }
    for (const fn of this.listeners) fn();
  }
  setScale(v: number) {
    this.set({ ...this.prefs, scale: clampScale(v) });
  }
  setMotion(motion: boolean) {
    this.set({ ...this.prefs, motion });
  }
  setOpensOn(opensOn: OpensOn) {
    this.set({ ...this.prefs, opensOn });
  }
  setDensity(density: Density) {
    this.set({ ...this.prefs, density });
  }
  setClock(clock: ClockMode) {
    this.set({ ...this.prefs, clock });
  }
  reset() {
    this.set(ADMIN_DEFAULTS);
  }
  private show(p: AdminPrefs) {
    applyScale(p.scale, this.root);
    applyMotion(p.motion, this.root);
  }
  /** Draws `next` at once and, when `keep`, sends only the fields that changed; a refused write draws what the server holds. */
  private set(next: AdminPrefs, keep = true) {
    const changed = (Object.keys(next) as (keyof AdminPrefs)[]).filter((k) => next[k] !== this.prefs[k]);
    if (!changed.length) return;
    this.prefs = next;
    this.show(next);
    for (const fn of this.listeners) fn();
    if (keep) void this.keep({ prefs: Object.fromEntries(changed.map((k) => [k, next[k]])) });
  }
}
