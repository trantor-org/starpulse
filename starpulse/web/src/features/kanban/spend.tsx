import type { ReactNode } from "react";
import type { SpendPhase } from "../../api";
import { lower, upper } from "../../shared/upper";

/** Weighted tokens as `812`, `4.2K`, `1.3M`. */
export function compactWte(wte: number): string {
  // each bound is where the smaller unit's rounding reaches the next one
  if (wte >= 999_500) return `${(wte / 1e6).toFixed(1)}M`;
  if (wte >= 999.5) return `${(wte / 1e3).toFixed(wte >= 99_950 ? 0 : 1)}K`;
  return String(Math.round(wte));
}

/** A row the rail draws: a phase the read names, or the parts of Build as one. */
export type PhaseRow = Omit<SpendPhase, "phase"> & { phase: SpendPhase["phase"] | "build" };

const PHASES = ["build", "qa", "deliver", "review_fix"];
const PHASE_NAME: Record<string, string> = { build: "Build", qa: "QA", deliver: "Deliver", review_fix: "Review fix" };
/** The parts of Build the spend read tells apart. */
const BUILD = ["setup", "discovery", "implement"];

/** The parts of Build as its one row. A model is a background one there only when no part ran on it otherwise. */
function buildOf(parts: SpendPhase[]): PhaseRow {
  const sum = (key: "steps" | "wte" | "compactions") => parts.reduce((n, r) => n + r[key], 0),
    models = [...new Set(parts.flatMap((r) => r.models))],
    own = parts.flatMap((r) => r.models.filter((m) => !r.background_models.includes(m)));
  return {
    ...parts[0],
    phase: "build",
    steps: sum("steps"),
    wte: sum("wte"),
    compactions: sum("compactions"),
    sessions: parts.find((r) => r.sessions != null)?.sessions ?? null,
    models,
    background_models: models.filter((m) => !own.includes(m)),
  };
}

/** The task's phases in lifecycle order. */
export function phasesOf(rows: SpendPhase[], task: string): PhaseRow[] {
  const mine = rows.filter((r) => r.task === task),
    parts = mine.filter((r) => BUILD.includes(lower(r.phase)));
  return [...(parts.length ? [buildOf(parts)] : []), ...mine.filter((r) => !parts.includes(r))].sort(
    (a, b) => PHASES.indexOf(lower(a.phase)) - PHASES.indexOf(lower(b.phase)),
  );
}

/** Each model once, `haiku-4-5` for `claude-haiku-4-5-20251001`: the vendor prefix and the date say nothing in a narrow rail. */
const shortModels = (models: string[]): string[] => [
  ...new Set(models.map((m) => m.replace(/^claude-/, "").replace(/-\d{8}$/, ""))),
];

/** ` · sonnet-5-5 · background: haiku-5-5`: the models the work ran on, then the ones only the harness's background calls used, so the latter never read as the holder's or a lens's. */
const models = (r: PhaseRow): string => {
  const own = shortModels(r.models.filter((m) => !r.background_models.includes(m)));
  const background = shortModels(r.background_models).filter((m) => !own.includes(m));
  return [own.join(", "), background.length > 0 ? `background: ${background.join(", ")}` : ""]
    .filter(Boolean)
    .map((part) => ` · ${part}`)
    .join("");
};

/** `1 step`, `3 steps`. */
export const plural = (n: number, one: string): string => `${n} ${one}${n === 1 ? "" : "s"}`;

/** A phase's grey line: its steps, the sessions bound to the task (the read counts them on Build alone), its compactions, then its models. */
const greyLine = (r: PhaseRow): string =>
  [
    plural(r.steps, "step"),
    r.sessions != null && plural(r.sessions, "session"),
    r.compactions > 0 && plural(r.compactions, "compaction"),
  ]
    .filter(Boolean)
    .join(" · ") + models(r);

/** The Spend section's lines, the same in every state so the rail grows only by the grey lines that wrap: the total line, then a row per lifecycle phase, a ghost under each while the read is `pending`. */
function SpendFrame({ head, rows = [], pending }: { head: ReactNode; rows?: PhaseRow[]; pending?: boolean }) {
  const top = Math.max(...rows.map((r) => r.wte), 1);
  return (
    <div className={pending ? "spend skel" : "spend"} aria-busy={pending}>
      <div className="spend-total">{head}</div>
      {PHASES.map((phase) => {
        const r = rows.find((row) => upper(row.phase) === upper(phase));
        const sub = r && greyLine(r);
        return (
          <div className="spend-row" key={phase} data-phase={phase}>
            <span className="ph">{PHASE_NAME[phase]}</span>
            <span className="bar">{r && <i style={{ width: `${Math.max((r.wte / top) * 100, 2)}%` }} />}</span>
            <span className="v">{r ? compactWte(r.wte) : !pending && "—"}</span>
            <span className="sub" title={sub}>
              {pending ? (
                <i className="ghost" />
              ) : (
                // a hyphenated word is a model's name, kept whole when the line wraps
                sub?.split(/([\w.]+-[\w.-]+)/).map((part, i) => (i % 2 ? <span key={i}>{part}</span> : part))
              )}
            </span>
          </div>
        );
      })}
      {rows[0]?.overcounted && (
        <div>
          <span className="spend-flag">reads high</span>{" "}
          <span className="k">older model calls are counted more than once</span>
        </div>
      )}
    </div>
  );
}

/** The task drawer's Spend section body: the task's weighted tokens by phase, flagged when far above its kind and size norm. */
export function SpendRows({ rows }: { rows: PhaseRow[] }) {
  if (rows.length === 0) return <SpendFrame head={<span className="none">No spend in the last 7 days</span>} />;
  const total = rows[0].task_wte;
  const norm = rows[0].norm_wte;
  const noNorm = norm == null ? `no norm: ${rows.find((r) => r.no_norm_reason)?.no_norm_reason}` : undefined;
  return (
    <SpendFrame
      rows={rows}
      head={
        <>
          <span
            className="big"
            title="Weighted token equivalents: an uncached input token is 1, a cache write 1.25, a cache read 0.1, an output token 5"
          >
            {compactWte(total)} WTE
          </span>
          {rows[0].overcounted && <span className="spend-flag">reads high</span>}
          {rows[0].above_norm && norm != null && (
            <span
              className="spend-flag"
              title={`Median for ${rows[0].kind ?? "?"} size ${rows[0].size ?? "?"} on ${rows[0].norm_profile ?? "?"}: ${compactWte(norm)} WTE`}
            >
              {(total / norm).toFixed(1)}× norm{!rows[0].overcounted && ` (${compactWte(norm)})`}
            </span>
          )}
          {!rows[0].above_norm && norm != null && <span className="k">norm {compactWte(norm)}</span>}
          {noNorm && (
            <span className="k" title={noNorm}>
              {noNorm}
            </span>
          )}
        </>
      }
    />
  );
}

/** The Spend section of a task: `spend` is its phases, undefined until its read lands (a skeleton of the phase rows' loaded height) and null once that read failed ("Spend unavailable"). */
export function SpendRail({ task, spend }: { task: string; spend: SpendPhase[] | null | undefined }) {
  if (spend === undefined)
    return (
      <SpendFrame
        pending
        head={
          <span className="none" role="status">
            Reading spend…
          </span>
        }
      />
    );
  if (spend === null)
    return (
      <SpendFrame
        head={
          <span className="none" role="status">
            Spend unavailable
          </span>
        }
      />
    );
  return <SpendRows rows={phasesOf(spend, task)} />;
}
