import { useEffect, useState, type ReactNode } from "react";
import { apiFetch } from "../../api/apiFetch";
import { taskQuery } from "../../api/taskQuery";
import type { SpendPhase, SpendSplit } from "../../api";

/** How long the page keeps a task's spend answer: the report folds a week of model requests, so the drawer asks once a minute at most per task. */
const TTL_MS = 60_000;
/** A failed read is asked again after this, so a blip does not read as a minute of nothing. */
const FAILED_TTL_MS = 5_000;

/** Every field of a `SpendPhase` the rail draws or totals. */
const SPEND_FIELDS =
  "task phase kind size steps input output cache_read cache_write wte compactions models profile task_wte norm_wte above_norm phase_norm_wte norm_profile no_norm_reason phase_above_norm overcounted";

/** A task's spend phases and the split-out members it was, or became, a party to. */
export interface TaskSpend { spend: SpendPhase[]; spendSplits: SpendSplit[] }

const cached = new Map<string, { at: number; ttl: number; answer: Promise<TaskSpend | null> }>();

/** A read the server has not answered by then is abandoned: a stalled server would otherwise leave the rail on its skeleton for good. */
const READ_TIMEOUT_MS = 15_000;

/** One task's phases over the last week and its split-out members; `null` when the read is refused, unanswered after `READ_TIMEOUT_MS` (the request is aborted) or answers something else, kept for a few seconds only. */
export function fetchSpend(task: string, fetcher: typeof apiFetch = apiFetch, now: number = Date.now()): Promise<TaskSpend | null> {
  const kept = cached.get(task);
  if (kept && now - kept.at < kept.ttl) return kept.answer;
  const answer = (async (): Promise<TaskSpend | null> => {
    const abort = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    const timedOut = new Promise<null>((resolve) => { timer = setTimeout(() => { abort.abort(); resolve(null); }, READ_TIMEOUT_MS); });
    try {
      const found = await Promise.race([taskQuery<TaskSpend>(task, `spend { ${SPEND_FIELDS} } spendSplits { umbrella member task }`, fetcher, abort.signal), timedOut]);
      return Array.isArray(found?.spend) && Array.isArray(found.spendSplits) ? found : null;
    } catch {
      return null;
    } finally {
      clearTimeout(timer);
    }
  })();
  const entry = { at: now, ttl: TTL_MS, answer };
  cached.set(task, entry);
  void answer.then((found) => { if (found === null) entry.ttl = FAILED_TTL_MS; });
  return answer;
}

/** Forget the cached answers, so the next read asks again. */
export const forgetSpend = (): void => { cached.clear(); };

/** Weighted tokens as `812`, `4.2K`, `1.3M`. */
export function compactWte(wte: number): string {
  // each bound is where the smaller unit's rounding reaches the next one
  if (wte >= 999_500) return `${(wte / 1e6).toFixed(1)}M`;
  if (wte >= 999.5) return `${(wte / 1e3).toFixed(wte >= 99_950 ? 0 : 1)}K`;
  return String(Math.round(wte));
}

const PHASES = ["setup", "implement", "qa", "deliver", "review_fix"];
const PHASE_NAME: Record<string, string> = { setup: "Setup", implement: "Implement", qa: "QA", deliver: "Deliver", review_fix: "Review fix" };

/** The task's phases in lifecycle order. */
export const phasesOf = (rows: SpendPhase[], task: string): SpendPhase[] =>
  rows.filter((r) => r.task === task).sort((a, b) => PHASES.indexOf(a.phase) - PHASES.indexOf(b.phase));

/** `sonnet-5-5` from `claude-sonnet-5-5`: the vendor prefix says nothing in a narrow rail. */
const shortModel = (model: string): string => model.replace(/^claude-/, "");

/** Each split-out task's own weighted tokens over the last week, by task id; `null` when its read failed. */
export type SplitSpend = Record<string, number | null>;

/** The Spend section's lines, the same in every state so the rail holds one height from its first frame: the total line, then a row per lifecycle phase, a ghost under each while the read is `pending`, then on a batch umbrella a bar summing the tasks split out of it, scaled with the phases. */
function SpendFrame({ head, rows = [], pending, split = {} }: { head: ReactNode; rows?: SpendPhase[]; pending?: boolean; split?: SplitSpend }) {
  const tasks = Object.values(split);
  const splitWte = tasks.includes(null) ? null : (tasks as number[]).reduce((sum, wte) => sum + wte, 0);
  const top = Math.max(...rows.map((r) => r.wte), splitWte ?? 0, 1);
  return <div className={pending ? "spend skel" : "spend"} aria-busy={pending}>
    <div className="spend-total">{head}</div>
    {PHASES.map((phase) => {
      const r = rows.find((row) => row.phase === phase);
      const sub = r && `${r.steps} step${r.steps === 1 ? "" : "s"}${r.compactions > 0 ? ` · ${r.compactions} compaction${r.compactions === 1 ? "" : "s"}` : ""}${r.models.length > 0 ? ` · ${r.models.map(shortModel).join(", ")}` : ""}`;
      return <div className="spend-row" key={phase} data-phase={phase}>
        <span className="ph">{PHASE_NAME[phase]}</span>
        <span className="bar">{r && <i style={{ width: `${Math.max((r.wte / top) * 100, 2)}%` }} />}</span>
        <span className="v">{r ? compactWte(r.wte) : !pending && "—"}</span>
        <span className="sub" title={sub}>{pending ? <i className="ghost" /> : sub}</span>
      </div>;
    })}
    {tasks.length > 0 && <div className="spend-row" data-phase="split">
      <span className="ph">Split out</span>
      <span className="bar">{splitWte != null && splitWte > 0 && <i style={{ width: `${Math.max((splitWte / top) * 100, 2)}%` }} />}</span>
      <span className="v">{splitWte == null ? "—" : compactWte(splitWte)}</span>
      <span className="sub">{splitWte == null ? "spend unavailable" : tasks.length === 1 ? "1 task, billed on its own" : `${tasks.length} tasks, each billed on its own`}</span>
    </div>}
    {rows[0]?.overcounted && <div><span className="spend-flag">reads high</span> <span className="k">older model calls are counted more than once</span></div>}
  </div>;
}

/** The task drawer's Spend section body: the task's weighted tokens by phase, flagged when far above its kind and size norm. */
export function SpendRows({ rows, split }: { rows: SpendPhase[]; split?: SplitSpend }) {
  if (rows.length === 0) return <SpendFrame split={split} head={<span className="none">No spend in the last 7 days</span>} />;
  const total = rows[0].task_wte;
  const norm = rows[0].norm_wte;
  const noNorm = norm == null ? `no norm: ${rows.find((r) => r.no_norm_reason)?.no_norm_reason}` : undefined;
  return <SpendFrame rows={rows} split={split} head={<>
    <span className="big" title="Weighted token equivalents: an uncached input token is 1, a cache write 1.25, a cache read 0.1, an output token 5">{compactWte(total)} WTE</span>
    {rows[0].above_norm && norm != null && <span className="spend-flag" title={`Median for ${rows[0].kind ?? "?"} size ${rows[0].size ?? "?"} on ${rows[0].norm_profile ?? "?"}: ${compactWte(norm)} WTE`}>{(total / norm).toFixed(1)}× norm ({compactWte(norm)})</span>}
    {!rows[0].above_norm && norm != null && <span className="k">norm {compactWte(norm)}</span>}
    {noNorm && <span className="k" title={noNorm}>{noNorm}</span>}
  </>} />;
}

/** `4.2K WTE`, the spend a split-out task records on itself. */
const splitText = (wte: number | null | undefined): string => wte == null ? "spend unavailable" : wte > 0 ? `${compactWte(wte)} WTE` : "no spend in 7 days";

/** The split-out members that tie this task's spend to another task's: the tasks split out of it, each opening the task its own spend is recorded on, and the umbrella that was billed for it. */
function SplitRows({ task, splits, split, high, open }: { task: string; splits: SpendSplit[]; split: SplitSpend; high: string[]; open: (id: string) => void }) {
  // a marked row wraps: its "reads high" ends the line, which an ellipsis would cut
  const row = (id: string, text: string, marked = false) => <button key={id} className="dep" onClick={() => open(id)}><span className="id">{id}</span><span className={marked ? "tt wrap" : "tt"} title={text}>{text}</span></button>;
  const out = splits.filter((s) => s.umbrella === task);
  const from = splits.filter((s) => s.task === task);
  if (out.length + from.length === 0) return null;
  return <div className="deps">
    {out.length > 0 && <div className="lb">Split-out tasks</div>}
    {out.map((s) => row(s.task, `member ${s.member} · ${splitText(split[s.task])}${high.includes(s.task) ? " · reads high" : ""}`, high.includes(s.task)))}
    {from.length > 0 && <div className="lb">Billed before the split to</div>}
    {from.map((s) => row(s.umbrella, `as member ${s.member}`))}
  </div>;
}

/** The task's spend and split-out members, and each split-out task's own spend total, read once per minute per task; until the read answers a skeleton of the phase rows' loaded height (the split rows, which few tasks have, appear below them), "Spend unavailable" when it fails; a failed read, its own or a split-out task's, is read again after `FAILED_TTL_MS` until it answers. */
export function SpendRail({ task, open }: { task: string; open: (id: string) => void }) {
  const [read, setRead] = useState<(TaskSpend & { split: SplitSpend; high: string[] }) | null | "unavailable">(null);
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    let live = true;
    let retry: ReturnType<typeof setTimeout> | undefined;
    void fetchSpend(task).then(async (found) => {
      const out = found?.spendSplits.filter((s) => s.umbrella === task).map((s) => s.task) ?? [];
      const totals = await Promise.all(out.map(async (id) => {
        const theirs = await fetchSpend(id);
        const first = theirs && phasesOf(theirs.spend, id)[0];
        return [id, theirs && (first?.task_wte ?? 0), first?.overcounted] as const;
      }));
      if (!live) return;
      setRead(found ? { ...found, split: Object.fromEntries(totals.map(([id, total]) => [id, total])), high: totals.filter(([, , over]) => over).map(([id]) => id) } : "unavailable");
      if (found === null || totals.some(([, total]) => total === null)) retry = setTimeout(() => setAttempt((n) => n + 1), FAILED_TTL_MS);
    });
    return () => { live = false; clearTimeout(retry); };
  }, [task, attempt]);
  if (read === null) return <SpendFrame pending head={<span className="none" role="status">Reading spend…</span>} />;
  if (read === "unavailable") return <SpendFrame head={<span className="none" role="status">Spend unavailable</span>} />;
  return <>
    <SpendRows rows={phasesOf(read.spend, task)} split={read.split} />
    <SplitRows task={task} splits={read.spendSplits} split={read.split} high={read.high} open={open} />
  </>;
}
