// What the DAGs catalog and a DAG's modal both draw: the state dot, the step star map (small in a row, large in the modal),
// the last-run line, the pool text and a Board tie's chip. Steps and links are drawn in DAG_COLOR.
import type { CSSProperties, ReactNode } from "react";
import type { DagStep, Rerun } from "../../api";
import {
  ago,
  bigPlace,
  chartHeight,
  place,
  stepLabels,
  stepNote,
  took,
  type Phase,
  type Row,
  type Tie,
} from "./dagsModel";
import { DAG_COLOR } from "../../render/draw";
import { orbiterLook } from "../../render/boardDraw";
import { useId } from "react";
import { lower, upper } from "../../shared/upper";

/** A step's ink: its status colour, and the slate for a step with no run behind it, which the Star Map's near-black track colour leaves unreadable in a row. */
const ink = (status: string) =>
  upper(status) === "NOT_STARTED" ? "var(--slate)" : (DAG_COLOR[upper(status)] ?? DAG_COLOR.ABORTED);

/** A step: a ring in its status colour round a core dot, the row showing through, a little dimmer before it runs. */
export function StepStar({ x, y, r, status }: { x: number; y: number; r: number; status: string }) {
  const c = ink(status),
    idle = upper(status) === "NOT_STARTED";
  return (
    <g className={`step s-${upper(status)}`}>
      <circle
        cx={x}
        cy={y}
        r={r}
        fill="none"
        stroke={c}
        strokeOpacity={idle ? 0.8 : 0.85}
        strokeWidth={1}
        className="ring"
      />
      <circle cx={x} cy={y} r={r * 0.34} fill={c} fillOpacity={idle ? 0.8 : 0.9} className="core" />
    </g>
  );
}

/** A dependency: a dashed curve shaded from one step's colour to the next, streaming toward the step that waits
 *  in the row the pointer or keyboard rests on and in the open DAG's chart (style.css); brighter and heavier while either end runs. A link
 *  into a wrapped band of the modal's chart drops beside its step to that band's `bus` line, runs along it and curves into the step from the left. */
function Link({
  id,
  a,
  b,
  r,
  from,
  to,
  bus,
}: {
  id: string;
  a: { x: number; y: number };
  b: { x: number; y: number };
  r: number;
  from: string;
  to: string;
  bus?: number;
}) {
  const hot = upper(from) === "RUNNING" || upper(to) === "RUNNING",
    dx = (b.x - a.x) / 2,
    [x0, x1] = [a.x + r, b.x - r];
  const drop = a.x + r + 14,
    turn = b.x - r - 28;
  const d =
    bus === undefined
      ? `M${x0} ${a.y}C${a.x + dx} ${a.y} ${b.x - dx} ${b.y} ${x1} ${b.y}`
      : `M${x0} ${a.y}Q${drop} ${a.y} ${drop} ${a.y + 10}V${bus - 10}Q${drop} ${bus} ${drop - 10} ${bus}H${turn}C${turn + 18} ${bus} ${turn} ${b.y} ${x1} ${b.y}`;
  return (
    <>
      <linearGradient id={id} gradientUnits="userSpaceOnUse" x1={x0} y1={a.y} x2={x1} y2={b.y}>
        <stop offset="0" stopColor={ink(from)} />
        <stop offset="1" stopColor={ink(to)} />
      </linearGradient>
      <path
        d={d}
        fill="none"
        stroke={`url(#${id})`}
        strokeOpacity={hot ? 0.8 : 0.55}
        strokeWidth={hot ? 1.9 : 1}
        strokeDasharray="1.8 4.2"
        className={hot ? "link hot" : "link"}
      />
    </>
  );
}

const PHASE_STATUS: Record<Uppercase<Phase>, string> = {
  RUNNING: "running",
  QUEUED: "queued",
  OK: "succeeded",
  FAILED: "failed",
  IDLE: "not_started",
};
const PHASE_TIP: Record<Uppercase<Phase>, string> = {
  RUNNING: "running",
  QUEUED: "queued",
  OK: "healthy",
  FAILED: "last run failed",
  IDLE: "never run",
};

/** A DAG's state as the Star Map draws its orbiter (boardDraw `orbiterLook`): a ring round a core dot in the run's colour, the Spinner's quarter-arc
 *  turning while it runs, a dashed outer ring after a failed run, grey while it waits. */
export const Orb = ({ phase, big = false }: { phase: Phase; big?: boolean }) => {
  const look = orbiterLook(PHASE_STATUS[upper(phase)]),
    c = look.color,
    lit = look.spin || look.dashed;
  return (
    <i className={`orb o-${upper(phase)}${big ? " big" : ""}`} aria-hidden="true" title={PHASE_TIP[upper(phase)]}>
      <svg viewBox="-9 -9 18 18">
        <circle r={5} fill="none" stroke={c} strokeOpacity={lit ? 0.95 : 0.6} strokeWidth={1.3} className="ring" />
        <circle r={5 * (look.spin ? 0.45 : 0.4)} fill={c} fillOpacity={lit ? 0.95 : 0.7} className="core" />
        {look.spin && (
          <path
            d="M 0 -8.5 A 8.5 8.5 0 0 1 8.5 0"
            fill="none"
            stroke={c}
            strokeOpacity={0.9}
            strokeWidth={1.4}
            className="spin"
          />
        )}
        {look.dashed && (
          <circle
            r={8.5}
            fill="none"
            stroke={c}
            strokeOpacity={0.7}
            strokeWidth={1}
            strokeDasharray="2 2"
            className="fail-ring"
          />
        )}
      </svg>
    </i>
  );
};

/** A name cut to `n` characters with an ellipsis: the strip draws outside its box, so its text must fit. */
const fit = (t: string, n: number) => (t.length <= n ? t : `${t.slice(0, Math.max(1, Math.floor(n) - 1))}…`);
/** What one character of a step's name measures on screen: the page's text scale (`--fs`) times the chart's base size. The Admin sets the scale
 *  inline on `<html>`, which answers without the style recalculation `getComputedStyle` forces after every DOM change. */
export const labelPx = () => 6.1 * (Number(document.documentElement.style.getPropertyValue("--fs")) || 1);

/** The modal chart's size for a DAG in `room` pixels: as wide as its steps and their names need, or as the steps spread when nothing squeezes them up
 *  to `room`, and as high as its widest column; a DAG whose steps need more than `room` wraps onto bands below. The modal's own width follows it. */
export function chartBox(r: Row, room = Infinity) {
  const px = labelPx(),
    least = bigPlace(r.job.steps, 0, 100, px, room);
  if (least.tops.length > 1) return { w: least.span, h: least.tall, room };
  return {
    w: Math.min(room, Math.max(least.span, bigPlace(r.job.steps, 1e6, 100, px).span)),
    h: chartHeight(least.wide),
    room,
  };
}

/** How many past runs a step's history strip has room for. */
const SLOTS = 5;

/** A DAG's step history: one line per step, named by its chart label and indented under the step whose name it continues, its last runs as a strip of ticks oldest to newest in each run's status colour, an empty slot for a run not made. */
export function StepHistory({ steps, rerun }: { steps: DagStep[]; rerun: Rerun | null }) {
  const label = stepLabels(steps);
  return (
    <ul className="hist">
      {steps.map((s) => {
        const runs = [...s.last].reverse(),
          note = stepNote(s, rerun),
          sub = steps.some((o) => s.name.startsWith(`${o.name} / `));
        return (
          <li key={s.name} className={sub ? "sub" : undefined}>
            <span className="nm" title={s.name}>
              {label[s.name]}
            </span>
            <span
              className="runs"
              role="img"
              aria-label={
                runs.length ? `last runs, oldest first: ${lower(runs.join(", ")).replace(/_/g, " ")}` : "no runs yet"
              }
            >
              {Array.from({ length: SLOTS }, (_, i) => {
                const v = runs[i - (SLOTS - runs.length)];
                return <i key={i} className={v ? `s-${upper(v)}` : ""} title={lower(v)?.replace("_", " ")} />;
              })}
            </span>
            {note && <span className="note k">{note}</span>}
          </li>
        );
      })}
    </ul>
  );
}

/** A DAG's steps as a star map: one star per step in its status colour, joined by its dependencies; the running step burns
 *  and an agent step is ringed. `big` is the modal's chart: larger stars, each named, a fan folded into sub-columns. */
export function Strip({
  r,
  w = 220,
  h = 20,
  big = false,
  room = Infinity,
}: {
  r: Row;
  w?: number;
  h?: number;
  big?: boolean;
  room?: number;
}) {
  const st = r.job.steps;
  // a folded fan's sub-columns sit a small star's width and a gap apart, and a strip whose column stacks draws small stars
  const p = big ? bigPlace(st, w, h - 12, labelPx(), room) : place(st, w, h, 7, 3, 8, 34, Math.min(7, (h - 6) / 2));
  const rr = big ? 6 : st.length > 9 || p.wide > 1 ? 3 : 4,
    uid = useId().replace(/:/g, "");
  const at = (n: string) => r.steps[n] ?? "not_started";
  return (
    <svg
      className={`dstrip${big ? " big" : ""}`}
      width={big ? w : "100%"}
      height={h}
      viewBox={`0 0 ${w} ${h}`}
      preserveAspectRatio="xMinYMid meet"
      aria-hidden={!big}
    >
      {st.flatMap((s) =>
        s.depends
          .filter((d) => p.at[d])
          .map((d) => (
            <Link
              key={d + ">" + s.name}
              id={`${uid}-${d}-${s.name}`.replace(/[^\w-]/g, "_")}
              a={p.at[d]}
              b={p.at[s.name]}
              r={rr}
              from={at(d)}
              to={at(s.name)}
              bus={p.band[s.name] > p.band[d] ? p.bus(p.band[s.name]) : undefined}
            />
          )),
      )}
      {st.map((s) => {
        const v = at(s.name),
          { x, y } = p.at[s.name];
        return (
          <g key={s.name} className={`sd s-${upper(v)}`}>
            <StepStar x={x} y={y} r={rr} status={v} />
            {upper(s.kind) === "AGENT" && (
              <circle
                cx={x}
                cy={y}
                r={rr + (big ? 4 : 2.5)}
                fill="none"
                stroke="var(--agent)"
                strokeWidth={big ? 1 : 0.7}
              />
            )}
            {big && (
              <text x={x} y={y + (p.up(s.name) ? -14 : 22)} className={upper(v) === "RUNNING" ? "hot" : undefined}>
                {p.label[s.name] ?? s.name}
              </text>
            )}
            <title>{`${s.name}: ${lower(v).replace("_", " ")}${s.kind ? ` (${lower(s.kind)} step)` : ""}`}</title>
          </g>
        );
      })}
      {!big && st.length === 1 && (
        <text x={16} y={h / 2 + 3.5} className="one">
          {fit(st[0].name, (w - 22) / (labelPx() * 0.88))}
        </text>
      )}
    </svg>
  );
}

/** What a row's last-run cell says: the step a run is in and for how long, the step a run failed at, or when the last run ended and how long it took. */
export function lastLine(r: Row, now: number): ReactNode {
  if (upper(r.phase) === "RUNNING")
    return (
      <>
        <b className="hot">{r.step || "starting"}</b>
        {r.startedOn ? ` · ${took(r.startedOn, now)}` : ""}
      </>
    );
  if (upper(r.phase) === "QUEUED") return <b className="q">queued</b>;
  if (upper(r.phase) === "IDLE") return "never run";
  if (upper(r.phase) === "FAILED") {
    const at = Object.entries(r.steps).find(([, v]) => upper(v) === "FAILED" || upper(v) === "ABORTED")?.[0];
    return (
      <>
        <span className="bad">
          {upper(r.job.status) === "ABORTED" ? "aborted" : "failed"}
          {at ? ` at ${at}` : ""}
        </span>
        {r.finishedOn ? ` · ${ago(now, r.finishedOn)}` : ""}
      </>
    );
  }
  if (!r.finishedOn) return "ran";
  return (
    <>
      {ago(now, r.finishedOn)}
      {r.startedOn ? ` · ${took(r.startedOn, r.finishedOn)}` : ""}
    </>
  );
}

/** A Processing row's Elapsed and Progress cells: how long the run has gone, and how many steps are done and running. */
export function RunCells({ r, now }: { r: Row; now: number }) {
  const states = Object.values(r.steps),
    done = states.filter((v) => upper(v) === "SUCCEEDED" || upper(v) === "SKIPPED").length,
    live = states.filter((v) => upper(v) === "RUNNING").length;
  return (
    <>
      <span className="num">
        {upper(r.phase) === "RUNNING" && r.startedOn ? took(r.startedOn, now) : <span className="k">waiting</span>}
      </span>
      <span className="last">
        {upper(r.phase) === "QUEUED" ? (
          <b className="q">queued</b>
        ) : (
          <>
            <b className="hot">
              {done}/{states.length} done
            </b>
            {live ? ` · ${live} running` : ""}
          </>
        )}
      </span>
    </>
  );
}

/** An Idle row's Last run and Runs/24h cells: how the last run ended and when, and the last 24 hours' runs with their failure share (red from 10%). */
export function IdleCells({ r, now }: { r: Row; now: number }) {
  const when = r.finishedOn ? ` ${ago(now, r.finishedOn)}` : "";
  const { runCount, failureShare } = r.facts;
  const fail = failureShare == null ? null : Math.round(failureShare * 100);
  return (
    <>
      <span className="last">
        {upper(r.phase) === "IDLE" ? (
          <span className="none">never run</span>
        ) : upper(r.phase) === "FAILED" ? (
          <>
            <span className="bad">{upper(r.job.status) === "ABORTED" ? "aborted" : "failed"}</span>
            {when}
          </>
        ) : (
          <>
            <b>succeeded</b>
            {when}
          </>
        )}
      </span>
      <span className="num">
        {runCount.toLocaleString()}
        {fail !== null && <span className={fail >= 10 ? "bad" : "k"}> · {fail}% fail</span>}
      </span>
    </>
  );
}

/** A Board tie as the Kanban's label chip in the state's Board colour; `label` replaces its text where the modal names the kind. */
export function TieChip({ t, label }: { t: Tie; label?: string }) {
  return (
    <span className="tie" title={t.note} style={{ "--tc": t.color } as CSSProperties}>{`⇢ ${label ?? t.text}`}</span>
  );
}
