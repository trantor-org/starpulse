// A DAG's modal, opened from a row of the DAGs view in the Kanban task modal's frame, as wide as its graph needs: the title with its state dot and
// declared rerun safety, the full step chart, each step's history, this or the last run, the pool's queue slots, every Board tie with its note, and the links to its runner (its start page, and its newest run) in the footer.
import { useEffect, useState, type CSSProperties } from "react";
import type { JobBody, RunStatus } from "../../api";
import { readJob } from "../../api/jobReads";
import { chartBox, lastLine, Orb, StepHistory, Strip, TieChip } from "./DagParts";
import { ago, rerunLine, runTook, took, runner, short, ties, type DagData, type Row } from "./dagsModel";
import { lower, upper } from "../../shared/upper";

const STATE = (r: Row) =>
  upper(r.phase) === "OK"
    ? "healthy"
    : upper(r.phase) === "IDLE"
      ? "never run"
      : lower(upper(r.phase) === "FAILED" ? r.job.status : r.phase);

/** The colour class of a run's status word in the Runs list: `bad` for a failed or aborted run, `hot` while it runs, `q` while it waits. */
const RUN_CLASS: Partial<Record<Uppercase<RunStatus>, string>> = {
  FAILED: "bad",
  ABORTED: "bad",
  RUNNING: "hot",
  QUEUED: "q",
};

/** The modal's narrowest width, and what its frame takes from the chart's: the body's side padding. */
const MIN_WIDTH = 640,
  CHROME = 52;
/** The widest the modal grows before its chart wraps, and the phone width (style.css) at which it fills the screen and its body's padding narrows. */
const MAX_WIDTH = 1200,
  PHONE = 900,
  PHONE_CHROME = 28;
/** The width the chart may take before it wraps: the modal at its widest on this viewport, less its frame. */
const roomFor = (vw: number) => (vw <= PHONE ? vw - PHONE_CHROME : Math.min(vw - 40, MAX_WIDTH) - CHROME);

/** The open job's own read, asked on open and again when a change moves its row; null until the first answer, and what was last read stays until the next one. */
function useJob(r: Row): { job: JobBody | null } | null {
  const [read, setRead] = useState<{ name: string; job: JobBody | null } | null>(null);
  const { name, job: row } = r;
  useEffect(() => {
    let wanted = true;
    const keep = (job: JobBody | null) =>
      wanted && setRead((was) => ({ name, job: job ?? (was?.name === name ? was.job : null) }));
    readJob(name).then(keep, () => keep(null));
    return () => {
      wanted = false;
    };
  }, [name, row]);
  return read?.name === name ? read : null;
}

export function DagModal({ data, r, now, close }: { data: DagData; r: Row; now: number; close: () => void }) {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && !e.defaultPrevented && close();
    addEventListener("keydown", onKey);
    return () => removeEventListener("keydown", onKey);
  }, [close]);
  const [vw, setVw] = useState(innerWidth);
  useEffect(() => {
    const onResize = () => setVw(innerWidth);
    addEventListener("resize", onResize);
    return () => removeEventListener("resize", onResize);
  }, []);
  const read = useJob(r),
    job = read?.job,
    p95 = job?.p95Seconds;
  const pool = data.model.pools.find((p) => p.name === r.job.pool),
    board = ties(data, r.name),
    box = chartBox(r, roomFor(vw)),
    rerun = rerunLine(r.job.rerun),
    live = job?.active ?? [];
  const runs = job?.runs ?? [],
    where = runner(r.name),
    openRun = runs[0]?.url;
  return (
    <div id="kbm" onClick={(e) => e.target === e.currentTarget && close()}>
      <div
        className="modal tv dgm"
        role="dialog"
        aria-label={r.name}
        aria-busy={!read}
        style={{ "--dgw": `${Math.max(MIN_WIDTH, Math.ceil(box.w) + CHROME)}px` } as CSSProperties}
      >
        <button className="x" onClick={close} aria-label="Close">
          ✕
        </button>
        <div className="tvhead">
          <h2>
            <Orb phase={r.phase} big />
            {short(r.name)}
          </h2>
          <div className="k">
            {r.name} · {STATE(r)} · {r.domain}
            {r.job.pool ? ` · pool ${short(r.job.pool)}` : ""}
          </div>
          {rerun && <div className="rerun k">{rerun}</div>}
        </div>
        <div className="tvbody">
          <section className="sec">
            <div className="sh">
              <span className="t">Steps</span>
              <span className="n">{r.job.steps.length}</span>
            </div>
            <div className="chart">
              <Strip r={r} w={box.w} h={box.h} room={box.room} big />
            </div>
          </section>
          <section className="sec">
            <div className="sh">
              <span className="t">Step history</span>
            </div>
            <StepHistory steps={r.job.steps} rerun={r.job.rerun} />
          </section>
          {read && !job && <div className="k">Could not read this job's runs.</div>}
          {!!runs.length && (
            <section className="sec runs">
              <div className="sh">
                <span className="t">Runs</span>
                <span className="n">{runs.length}</span>
              </div>
              {runs.map((x) => (
                <div className="k" key={x.key}>
                  <b className={RUN_CLASS[upper(x.status)]}>{lower(x.status)}</b>{" "}
                  {[x.line, runTook(x, now)].filter(Boolean).join(" · ")}
                  {x.url && (
                    <>
                      {" "}
                      ·{" "}
                      <a href={x.url} target="_blank" rel="noreferrer">
                        run ↗
                      </a>
                    </>
                  )}
                </div>
              ))}
            </section>
          )}
          <table>
            <tbody>
              <tr>
                <td>{upper(r.phase) === "RUNNING" || upper(r.phase) === "QUEUED" ? "this run" : "last run"}</td>
                <td>{lastLine(r, now)}</td>
              </tr>
              <tr>
                <td>started</td>
                <td>
                  {r.startedOn
                    ? `${new Date(r.startedOn * 1000).toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" })} (${ago(now, r.startedOn)})`
                    : "—"}
                </td>
              </tr>
              <tr>
                <td>duration</td>
                <td>{p95 == null ? "—" : `p95 ${took(0, p95)}`}</td>
              </tr>
              <tr>
                <td>run</td>
                <td className="mono">
                  {live[0]?.runId || r.job.runId || "—"}
                  {live.length > 1 ? ` + ${live.length - 1} more` : ""}
                </td>
              </tr>
              <tr>
                <td>queue</td>
                <td>
                  {pool ? (
                    <span className="slots">
                      {Array.from({ length: Math.min(pool.cap, 12) }, (_, i) => (
                        <i key={i} className={i < pool.running ? "on" : ""} />
                      ))}
                      {pool.cap > 12 && <em>…</em>}
                      <span>
                        {short(pool.name)}: {pool.running} of {pool.cap} running
                        {pool.queued ? `, ${pool.queued} queued` : ""}
                      </span>
                    </span>
                  ) : (
                    "no pool"
                  )}
                </td>
              </tr>
            </tbody>
          </table>
          <section className="sec">
            <div className="sh">
              <span className="t">Board</span>
            </div>
            {board.map((t) => (
              <div className="tierow" key={t.kind + t.text + (t.ev ?? "")}>
                <TieChip t={t} label={t.kind === "writes" ? `writes ${t.text}` : t.kind === "acts" ? "acts" : t.text} />
                <span className="k">{t.note}</span>
              </div>
            ))}
            {!board.length && <div className="k">No Board tie: this DAG neither moves a task nor is cued by one.</div>}
          </section>
        </div>
        {(r.job.startUrl || openRun) && (
          <div className="tvfoot">
            {r.job.startUrl && (
              <a
                className="startbtn"
                href={r.job.startUrl}
                target="_blank"
                rel="noreferrer"
                title={`Opens ${where}'s start page in a new tab`}
              >
                Run in {where} ↗
              </a>
            )}
            {openRun && (
              <a
                className="ghost"
                href={openRun}
                target="_blank"
                rel="noreferrer"
                title={`Opens this run on ${where} in a new tab`}
              >
                Open run ↗
              </a>
            )}
          </div>
        )}
      </div>
    </div>
  );
}
