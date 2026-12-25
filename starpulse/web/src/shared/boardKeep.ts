// How long each view keeps a Done card, as the server keeps it for every device (`board` of /api/v1/admin). The server drops a Done card beyond the
// longest of the two and validates the hours (1 to 720); each view filters its own on the page. An open task is never filtered.
export type KeepMode = "midnight" | "hours" | "off";
export interface Keep {
  keep: KeepMode;
  hours: number;
}
export type KeepView = "starmap" | "kanban";
export type BoardKeeps = Record<KeepView, Keep>;

export const KEEP_DEFAULT: Keep = { keep: "hours", hours: 24 };
export const KEEPS_DEFAULT: BoardKeeps = { starmap: KEEP_DEFAULT, kanban: KEEP_DEFAULT };

const DAY_S = 86400,
  MST_S = 7 * 3600;

/** Epoch seconds before which a Done card is gone: America/Phoenix midnight (UTC-7, no DST), `hours` ago, or never kept. */
export function keptSince(k: Keep, now: number): number {
  if (k.keep === "off") return Infinity;
  if (k.keep === "hours") return now - k.hours * 3600;
  return Math.floor((now - MST_S) / DAY_S) * DAY_S + MST_S;
}

const keepOf = (raw: unknown): Keep => {
  const r = typeof raw === "object" && raw !== null ? (raw as Record<string, unknown>) : {};
  const keep = r.keep === "midnight" || r.keep === "off" || r.keep === "hours" ? r.keep : KEEP_DEFAULT.keep;
  const hours =
    typeof r.hours === "number" && Number.isFinite(r.hours) && r.hours >= 1 && r.hours <= 720
      ? r.hours
      : KEEP_DEFAULT.hours;
  return { keep, hours };
};

/** What the server kept; absent or unreadable values give the default. */
export function loadKeeps(raw: unknown): BoardKeeps {
  const r = typeof raw === "object" && raw !== null ? (raw as Record<string, unknown>) : {};
  return { starmap: keepOf(r.starmap), kanban: keepOf(r.kanban) };
}
