// The tooltips of the DAGs tied to a Board state (D7b). Status lives here and in the drill-in, never as text on the map.
import type { TiedJob } from "../api";
import { clockHm, fmtAt, sameDay, type ClockMode } from "../shared/clock";
import type { Pivot, Orbiter } from "./dagTies";
import { esc } from "./panels";
import type { Sky } from "./sky";
import { lower, upper } from "../shared/upper";

export type TipSky = Pick<Sky, "dagBy" | "cues" | "board">;
interface Ctx {
  sky: TipSky;
  stateName: (id: string) => string;
}

/** A tied DAG's status as the tooltip names it: its last run's, a failed one standing until the next green run clears it. */
export const tieStatus = (d: TiedJob | undefined) =>
  upper(d?.status) === "FAILED" ? "failed · unresolved" : (lower(d?.status) ?? "");

/** When a tied DAG's last run ended, as its tooltip words it: the time, with the date when that was not today. */
export const lastRunText = (sec: number, now: number, mode: ClockMode) =>
  `last run ${sameDay(sec, now) ? clockHm(sec, mode) : fmtAt(sec, mode)} MST`;

/** A hangar's tooltip: the DAGs it holds with their status. */
export function pivotTip(h: Pick<Pivot, "state" | "orbs">, { sky, stateName }: Ctx): string {
  const rows = h.orbs.map(
    (o) =>
      `${esc(o.label)} <span class="k">${o.primary?.kind === "cue" ? "cued by" : "writes"} ${esc(o.primary?.event ?? "")} · ${esc(tieStatus(sky.dagBy[o.dag]))}</span>`,
  );
  return `<div class="k">DAGs that act on ${esc(stateName(h.state))}</div><div class="n">DAGs · ${esc(stateName(h.state))}</div>${rows.join("<br>")}`;
}

/** An orbiter's tooltip: its DAG's status and each tie. `last` words the DAG's last run. */
export function tieTip(o: Orbiter, { sky, stateName, last }: Ctx & { last: (d: TiedJob) => string }): string {
  const d = sky.dagBy[o.dag];
  const rows = o.anchors.map((a) => {
    if (upper(a.kind) === "WRITE") {
      const tr = sky.board.machine.transitions.find((x) => x.event === a.event);
      return `writes ${esc(a.event)} <span class="k">${tr ? `${esc(stateName(tr.source))} → ${esc(stateName(tr.target))}` : ""}</span>`;
    }
    return `cued by ${esc(a.event)}`;
  });
  for (const s of o.subs) rows.push(`writes the states of ${esc(s.flow)}`);
  return `<div class="k">DAG tied to the Board · ${esc(tieStatus(d))}</div><div class="n">${esc(o.dag)}</div>${rows.join("<br>")}${d?.finishedOn ? `<div class="k">${esc(last(d))}</div>` : ""}`;
}
