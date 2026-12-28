import { lower, upper } from "./upper";
// How long each view keeps a Done card, as the server keeps it for every device (`board` of /api/v1/admin). The server drops a Done card beyond the
// longest of the two and validates the hours (1 to 720); each view filters its own on the page. An open task is never filtered.
export type KeepMode = "midnight" | "hours" | "off";
export interface Keep {
  keep: KeepMode;
  hours: number;
}
export type KeepView = "starmap" | "kanban";
export type BoardKeeps = Record<KeepView, Keep> & {
  /** The IANA zone the server's day starts at midnight in; UTC until it says. */
  timezone: string;
};

export const KEEP_DEFAULT: Keep = { keep: "hours", hours: 24 };
export const KEEPS_DEFAULT: BoardKeeps = { starmap: KEEP_DEFAULT, kanban: KEEP_DEFAULT, timezone: "UTC" };

const DAY_S = 86400;

/** The epoch seconds that opened the `zone` day `now` falls in. A midnight the clock skips opens at the skip. */
function startOfDay(now: number, zone: string): number {
  const format = new Intl.DateTimeFormat("en-US", {
    timeZone: zone,
    hourCycle: "h23",
    year: "numeric",
    month: "numeric",
    day: "numeric",
    hour: "numeric",
    minute: "numeric",
    second: "numeric",
  });
  // what the zone's clock reads at `at`, as if that reading were UTC
  const wall = (at: number) => {
    const p = Object.fromEntries(format.formatToParts(at * 1000).map((part) => [part.type, Number(part.value)]));
    return Date.UTC(p.year, p.month - 1, p.day, p.hour, p.minute, p.second) / 1000;
  };
  const date = Math.floor(wall(now) / DAY_S) * DAY_S,
    guess = date - (wall(date) - date),
    start = date - (wall(guess) - guess);
  return wall(start) >= date ? start : guess;
}

// the Star Map asks once per card per frame, so the day last found answers until it ends
let day = { zone: "", from: 0, until: 0 };

/** Epoch seconds before which a Done card is gone: the last midnight in `zone`, `hours` ago, or never kept. */
export function keptSince(k: Keep, now: number, zone: string): number {
  if (upper(k.keep) === "OFF") return Infinity;
  if (upper(k.keep) === "HOURS") return now - k.hours * 3600;
  if (zone !== day.zone || now < day.from || now >= day.until) {
    const from = startOfDay(now, zone);
    day = { zone, from, until: startOfDay(from + 1.5 * DAY_S, zone) };
  }
  return day.from;
}

const keepOf = (raw: unknown): Keep => {
  const r = typeof raw === "object" && raw !== null ? (raw as Record<string, unknown>) : {};
  // held as the page writes it, whichever form the server kept it in
  const kept = upper(r.keep as string);
  const keep =
    kept === "MIDNIGHT" || kept === "OFF" || kept === "HOURS" ? (lower(kept) as KeepMode) : KEEP_DEFAULT.keep;
  const hours =
    typeof r.hours === "number" && Number.isFinite(r.hours) && r.hours >= 1 && r.hours <= 720
      ? r.hours
      : KEEP_DEFAULT.hours;
  return { keep, hours };
};

/** What the server kept and the zone it names; absent or unreadable values give the default. */
export function loadKeeps(raw: unknown, timezone?: unknown): BoardKeeps {
  const r = typeof raw === "object" && raw !== null ? (raw as Record<string, unknown>) : {};
  return {
    starmap: keepOf(r.starmap),
    kanban: keepOf(r.kanban),
    timezone: typeof timezone === "string" ? timezone : KEEPS_DEFAULT.timezone,
  };
}
