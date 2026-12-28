// The DAGs view: a view of its own beside the Kanban, in the Kanban's frame. One stage with two panes that are a DAG's activity state:
// Processing on the left, the DAGs with a run in flight, and Idle on the right, every other DAG, with the latest to finish on top.
// A row is its status indicator, its name over its schedule and pool, its steps as a step graph of rings and flow lines,
// the pane's columns (a run's progress, or its last run and statistics) and, on a DAG whose runner has a start page, a `Run in <runner> ↗` edge link to it. A row has no hover; a click anywhere on it opens its modal. The rows are the stage's
// children, placed by transform, so a DAG whose state changes glides to its other pane rather than being drawn there afresh.
import {
  memo,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
  type CSSProperties,
} from "react";
import { createPortal } from "react-dom";
import { DAG_PREFS_KEY, NO_DAG_FILTERS, useFilters } from "../../shared/viewPrefs";
import { DagModal } from "./DagModal";
import { jobsDerived } from "../../api/jobReads";
import { IdleCells, Orb, RunCells, Strip } from "./DagParts";
import { agedOut, captions, filterRows, panesOf, places, runner, short, type DagData, type Row } from "./dagsModel";
import { ChoiceMenu } from "../../shared/ChoiceMenu";
import { useViewActive } from "../../shared/Kept";
import { SearchClear } from "../../shared/SearchClear";
import { PHONE } from "../../shared/nav";
import { Viewport, ViewportRow } from "../../shared/ViewportRows";
import { upper } from "../../shared/upper";

/** The phone layout: a row takes two lines (the stylesheet's `max-width: 900px` query). */
const phone = () => window.matchMedia?.(PHONE).matches ?? false;
const onPhone = (change: () => void) => {
  const q = window.matchMedia?.(PHONE);
  q?.addEventListener("change", change);
  return () => q?.removeEventListener("change", change);
};

/** The width the two panes' fixed columns need side by side: Processing is 1 of 2.25 parts and Idle 1.25, each with its column sizes in the stylesheet (Steps at its side-by-side floor, 240px). Text size moves it, so it reads `--fs`. */
const sideBySide = (fs: number) => {
  const edge = 132 * fs;
  return 14 + Math.max(2.25 * (326 + 346 * fs + edge), 1.8 * (336 + 492 * fs + edge));
};

/** The width one stacked pane's fixed columns need: Idle's tracks (the wider pane) and their gaps, the row's left padding and its runner link's room. Text size moves it. */
const stackedNeed = (fs: number) => 13 + 10 + 132 * fs + 60 + 100 + 592 * fs;

/** Whether `el` is narrower than `need` at this text size; it reads again when `el` resizes or the text size changes. */
function useNarrow(el: HTMLElement | null, need: (fs: number) => number) {
  const [narrow, setNarrow] = useState(false);
  useEffect(() => {
    if (!el) return;
    const root = document.documentElement;
    const fit = () =>
      setNarrow(el.clientWidth > 0 && el.clientWidth < need(parseFloat(root.style.getPropertyValue("--fs")) || 1));
    fit();
    const size = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(fit);
    size?.observe(el);
    const scale = new MutationObserver(fit);
    scale.observe(root, { attributes: true, attributeFilter: ["style"] });
    return () => {
      size?.disconnect();
      scale.disconnect();
    };
  }, [el, need]);
  return narrow;
}

/** Run in <runner> ↗: the row's edge link to the runner's start page, in a new tab; none for a runner with no start page. It never opens the modal. */
function RunIn({ r }: { r: Row }) {
  if (!r.job.startUrl) return <span />;
  const label = `Run in ${runner(r.name)}`;
  return (
    <a
      className="runin edge"
      href={r.job.startUrl}
      target="_blank"
      rel="noreferrer"
      title={`${label}: opens its start page in a new tab`}
      aria-label={`Run ${short(r.name)} in ${runner(r.name)}, opens in a new tab`}
      onClick={(e) => e.stopPropagation()}
      onKeyDown={(e) => e.stopPropagation()}
    >
      <span>
        Run in <span className="nw">{runner(r.name)} ↗</span>
      </span>
    </a>
  );
}

/** The rows a pane draws before the stage reports what is on screen; a row's body mounts when it nears the viewport, so the first open builds a screenful rather than every job. */
const ROWS_AT_OPEN = 14;

interface RowProps {
  r: Row;
  now: number;
  open: (r: Row) => void;
  pane: Pane;
  col: number;
  hs: number;
  slot: number;
  k: number;
  band: boolean;
  caption: string | null;
  glide: Glide | undefined;
}

/** One DAG's row, a slot on the stage: where it sits is three custom properties, so a move between panes is its transform's transition and the one element is the whole animation. It draws again only when what it shows changed: its row's reference holds while its job does. */
const DagRow = memo(function DagRow({ r, now, open, pane, col, hs, slot, k, band, caption, glide }: RowProps) {
  const note = r.note;
  const at = { "--c": col, "--hs": hs, "--s": slot, "--k": k, "--b": Number(band) } as CSSProperties;
  return (
    <div
      className={`drow p-${upper(r.phase)}`}
      data-dag={r.name}
      data-pane={pane}
      data-glide={glide}
      style={at}
      tabIndex={0}
      onClick={() => open(r)}
      onKeyDown={(e) => e.key === "Enter" && e.target === e.currentTarget && open(r)}
    >
      {caption && <span className="cap">{caption}</span>}
      <ViewportRow initial={slot < ROWS_AT_OPEN} estimate={0}>
        <div className="body">
          <Orb phase={r.phase} />
          <span className="who">
            <span className="nm" title={r.name}>
              {short(r.name)}
            </span>
            <span className="sub" title={note || undefined}>
              {note || `${r.facts.schedule} · ${r.job.pool ? `pool ${short(r.job.pool)}` : "no pool"}`}
            </span>
          </span>
          <Strip r={r} w={220} h={30} />
          {pane === "processing" ? <RunCells r={r} now={now} /> : <IdleCells r={r} now={now} />}
          <RunIn r={r} />
        </div>
      </ViewportRow>
    </div>
  );
});

type Pane = "processing" | "idle";

const NO_ROWS: Row[] = [];
const NO_PANES = { processing: NO_ROWS, idle: NO_ROWS };

/** Each pane's column labels after the status and DAG columns, as the mockup heads them. */
const COLUMNS: Record<Pane, string[]> = {
  processing: ["Steps", "Elapsed", "Progress"],
  idle: ["Steps", "Last run", "Runs/24h"],
};
/** Which way a row glides: a finished DAG down into Idle, a starting one down to the bottom of Processing. */
type Glide = "finish" | "start";
/** How long a glide's marker holds, a little past its 640ms transition. */
const GLIDE_MS = 720;

/** The DAGs that changed pane since the last snapshot, by the way they glide, for as long as the glide lasts. It is set in the render that moves the rows, so the first frame of the move already carries it; the first snapshot, whose rows were never in a pane, moves none. */
function useGlides(pane: Map<string, Pane>) {
  const [seen, setSeen] = useState(pane);
  const [moving, setMoving] = useState<Map<string, Glide>>(new Map());
  if (pane !== seen) {
    setSeen(pane);
    const moved = new Map<string, Glide>();
    for (const [name, to] of pane) {
      const from = seen.get(name);
      if (from && from !== to) moved.set(name, to === "idle" ? "finish" : "start");
    }
    if (moved.size) setMoving(moved);
  }
  useEffect(() => {
    if (!moving.size) return;
    const id = setTimeout(() => setMoving(new Map()), GLIDE_MS);
    return () => clearTimeout(id);
  }, [moving]);
  return moving;
}

const plural = (n: number, one: string) => `${n} ${one}${n === 1 ? "" : "s"}`;

/** The DAGs view. `filterSlot` is the navigator's filter slot, where the DAG filter draws; with none the view has no filter field. */
export function Dags({ data, filterSlot = null }: { data: DagData | null; filterSlot?: HTMLElement | null }) {
  // the filters survive a reload, so the view opens as it was left
  const [kept, keep] = useFilters(DAG_PREFS_KEY, NO_DAG_FILTERS);
  const { q, dom } = kept;
  const setQ = (v: string) => keep({ q: v }),
    setDom = (v: string | null) => keep({ dom: v });
  const [menu, setMenu] = useState(false);
  const filterBox = useRef<HTMLInputElement>(null);
  const [opened, setOpened] = useState<string | null>(null);
  // the server's clock, read at each snapshot and counted on between them, so a browser clock that is off does not skew "5m ago"
  const [now, setNow] = useState(data?.now ?? 0),
    [seen, setSeen] = useState(data?.now ?? 0);
  if (data && data.now !== seen) {
    setSeen(data.now);
    setNow(data.now);
  }
  // a view that is left stands still: it counts no seconds until it is shown again
  const active = useViewActive();
  useEffect(() => {
    if (!active) return;
    const id = setInterval(() => setNow((n) => n + 1), 1000);
    return () => clearInterval(id);
  }, [active]);

  const model = data?.model;
  const held = model?.rows ?? NO_ROWS;
  // a job ages out of the last 24 hours with no event to say so, so the view drops it by its own clock; the names keep the rows'
  // reference until one does
  const gone = held
    .filter((r) => agedOut(r, now))
    .map((r) => r.name)
    .join("\n");
  const all = useMemo(() => {
    const out = new Set(gone.split("\n"));
    return gone ? held.filter((r) => !out.has(r.name)) : held;
  }, [held, gone]);
  const domains = useMemo(() => jobsDerived(all).domainCounts, [all]);
  // each change of the jobs brings the panes again, so a DAG whose run ended with no event to say so leaves Processing with the next one
  const rs = useMemo(() => filterRows(all, { q, dom }), [all, q, dom]);
  const split = useMemo(() => (model ? panesOf(model, rs) : NO_PANES), [model, rs]);
  const [page, setPage] = useState<HTMLElement | null>(null);
  const [stageEl, setStageEl] = useState<HTMLElement | null>(null);
  const phoned = useSyncExternalStore(onPhone, phone);
  const narrow = useNarrow(page, sideBySide);
  const small = phoned || narrow;
  // stacked, a stage narrower than one pane's columns takes the phone's two-line rows rather than clip them
  const tight = useNarrow(stageEl, stackedNeed);
  const compact = phoned || (narrow && tight);
  const { at, bands } = useMemo(() => places(split, small), [split, small]);
  const pane = useMemo(
    () =>
      new Map<string, Pane>([
        ...split.processing.map((r) => [r.name, "processing"] as const),
        ...split.idle.map((r) => [r.name, "idle"] as const),
      ]),
    [split],
  );
  const caps = useMemo(
    () =>
      new Map([
        ...captions(split.processing).map((c, i) => [split.processing[i].name, c] as const),
        ...captions(split.idle).map((c, i) => [split.idle[i].name, c] as const),
      ]),
    [split],
  );
  const gliding = useGlides(pane);
  // the handlers a row holds keep their reference, so a row draws again for its own change and not for the view's
  const openRow = useCallback((r: Row) => setOpened(r.name), []);
  if (!data)
    return (
      <main id="dg" ref={setPage}>
        <header>
          <span className="title">Jobs</span>
          <span className="count">no jobs read</span>
        </header>
      </main>
    );

  // a modal left open stays when its job ages out of the list behind it
  const shown = opened ? held.find((r) => r.name === opened) : undefined;
  const chip = (label: string, text: string | null) => (
    <span
      className={`fchip${text !== null ? " set" : ""}`}
      role="button"
      tabIndex={0}
      aria-haspopup="menu"
      aria-expanded={menu}
      onClick={() => setMenu((m) => !m)}
      onKeyDown={(e) => e.key === "Enter" && setMenu((m) => !m)}
    >
      {label}
      {text !== null && (
        <>
          : <b>{text}</b>
        </>
      )}{" "}
      ▾
    </span>
  );
  // the stage's height: the header slots and the rows of its taller column, or of both stacked at a phone's width
  const stacked = Math.max(split.processing.length, 1) + split.idle.length;
  const stage = {
    "--hsum": small ? 2 : 1,
    "--n": small ? stacked : Math.max(split.processing.length, split.idle.length, 1),
    "--K": bands,
  } as CSSProperties;
  const head = (id: Pane, title: string, n: number) => {
    const w = at.get(`${id}-head`)!;
    return (
      <div
        className="phead"
        data-pane={id}
        style={{ "--c": w.col, "--hs": w.hs, "--s": w.slot, "--k": w.k } as CSSProperties}
      >
        <span className="pt">{title}</span>
        <span className="c">{n}</span>
        <span className="cols" aria-hidden="true">
          <span />
          <span>DAG</span>
          {COLUMNS[id].map((c) => (
            <span key={c}>{c}</span>
          ))}
        </span>
      </div>
    );
  };

  return (
    <main id="dg" ref={setPage}>
      <header>
        <span className="title">Jobs</span>
        <span className="count">
          {plural(all.length, "job")} · {plural(domains.length, "domain")}
        </span>
      </header>
      {filterSlot &&
        createPortal(
          <div className="fw">
            <input
              id="dgq"
              ref={filterBox}
              type="text"
              placeholder="filter jobs by name, step or domain…"
              aria-label="Filter jobs by name, step or domain"
              autoComplete="off"
              spellCheck={false}
              value={q}
              onChange={(e) => setQ(e.target.value)}
              onKeyDown={(e) => e.key === "Escape" && setQ("")}
            />
            <SearchClear input={filterBox} value={q} clear={() => setQ("")} />
          </div>,
          filterSlot,
        )}
      <div className="filters">
        <div className="fw">
          {chip("Domain", dom)}
          {menu && (
            <ChoiceMenu
              title="Domain"
              options={domains.map((c) => ({ value: c.domain, count: c.count }))}
              value={dom}
              name={(v) => v}
              set={setDom}
              close={() => setMenu(false)}
            />
          )}
        </div>
        {(dom || q) && (
          <button className="clear" onClick={() => keep(NO_DAG_FILTERS)}>
            clear
          </button>
        )}
        <span className="shown">
          {rs.length === all.length ? `${all.length} shown` : `${rs.length} of ${all.length} shown`}
        </span>
      </div>
      {rs.length ? (
        <Viewport id="stage">
          <div ref={setStageEl} className={`dstage${small ? " stack" : ""}${compact ? " compact" : ""}`} style={stage}>
            {head("processing", "Processing", split.processing.length)}
            {head("idle", "Idle", split.idle.length)}
            {!split.processing.length && (
              <div
                className="phint"
                style={{ "--c": 0, "--hs": 1, "--s": 0, "--k": at.get("processing-hint")!.k } as CSSProperties}
              >
                Nothing is running
              </div>
            )}
            {rs.map((r) => {
              const w = at.get(r.name)!;
              return (
                <DagRow
                  key={r.name}
                  r={r}
                  now={now}
                  open={openRow}
                  pane={pane.get(r.name)!}
                  col={w.col}
                  hs={w.hs}
                  slot={w.slot}
                  k={w.k}
                  band={w.band}
                  caption={caps.get(r.name) ?? null}
                  glide={gliding.get(r.name)}
                />
              );
            })}
          </div>
        </Viewport>
      ) : (
        <div className="none">
          {all.length || model?.error
            ? "No DAG matches the filters."
            : "No job is running or ran in the last 24 hours."}
        </div>
      )}
      {shown && <DagModal data={data} r={shown} now={now} close={() => setOpened(null)} />}
    </main>
  );
}
