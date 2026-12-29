// The page's DOM around the canvas: the left navigator, always open,
// and the tooltip and panel the renderer fills. The canvas is the renderer's; this reads
// what it publishes and asks it to move.
import {
  Suspense,
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
  type ReactNode,
} from "react";
import { NO_STARMAP_FILTERS, STARMAP_PREFS_KEY, useFilters } from "./shared/viewPrefs";
import { AdminStore } from "./features/admin/adminPrefs";
import { applyTheme } from "./features/admin/theme/apply";
import { ThemeStore } from "./features/admin/theme/themeStore";
import { BoardKeepStore } from "./features/admin/boardKeep";
import { HudStore, type HudState } from "./render/hud";
import { BOARD, pathKey, type Path } from "./render/levels";
import { Crumb } from "./features/level/Crumb";
import { Queues } from "./features/fanout/Fanout";
import { Kept, revealKept } from "./shared/Kept";
import { SearchClear } from "./shared/SearchClear";
import { useScrollRest } from "./shared/scrollRest";
import { useBoardDrawn } from "./shared/boardDrawn";
import { whenDrawn } from "./shared/boardMark";
import { timeToPaint } from "./shared/timings";
import { boardCount } from "./host/derive";
import { Leaderboard } from "./features/kanban/Leaderboard";
import { MoveStore, postMove, fetchStanding } from "./features/kanban/move";
import { AdminPage, Clusters, Dags, Kanban, prefetchViews } from "./lazyViews";
import { ClustersGlyph } from "./features/clusters/ClustersGlyph";
import { roleOf } from "./features/kanban/kanbanModel";
import { boardView, onPhone, retired, shownView, viewOf, viewSearch, type ViewName } from "./shared/nav";
import { usePhone } from "./shared/usePhone";
import { renderer as makeRenderer } from "./render/renderer";
import type { Renderer } from "./render/rendererTypes";
import { booted } from "./boot";
import { search, type Target } from "./features/level/search";
import { StartStore, fetchHarnesses, postStart } from "./features/kanban/start";
import { upper } from "./shared/upper";

/** Keep page-wide React reconciliation outside the two-frame reveal and a rapid follow-up switch. */
const REVEAL_SETTLE_FRAMES = 8;

export function App() {
  // the page's entry starts the Board before this mounts and holds what it drew with; a page mounted on its own makes them here
  const [held] = useState(booted);
  const canvas = useRef<HTMLCanvasElement | null>(held?.canvas ?? null);
  const tip = useRef<HTMLDivElement | null>(held?.tip ?? null),
    panel = useRef<HTMLDivElement | null>(held?.panel ?? null);
  const renderer = useRef<Renderer | null>(held?.renderer ?? null);
  const [store] = useState(() => held?.store ?? new HudStore());
  const hud = useSyncExternalStore(store.subscribe, store.get);
  // the other views load once the Board is up, so the first switch to one finds it loaded
  const drawn = hud.tree !== null;
  useEffect(() => (drawn ? prefetchViews() : undefined), [drawn]);
  const [admin] = useState(() => held?.admin ?? new AdminStore());
  const [theme] = useState(() => held?.theme ?? new ThemeStore(applyTheme));
  const [board] = useState(() => held?.board ?? new BoardKeepStore());
  // a move outlives the view that made it: the card stays where it landed while the writer answers
  const [moves] = useState(() => new MoveStore(postMove, undefined, fetchStanding));
  // so does a started session: the card waits in In progress for its agent's claim whichever view is showing
  const [starts] = useState(() => new StartStore(postStart, moves));
  // no read of the page's own is sent ahead of the first cards
  useEffect(
    () =>
      void whenDrawn()
        .then(() => fetchHarnesses())
        .then((h) => starts.load(h)),
    [starts],
  );
  // a leaf of the Clusters view opens its modal over the view, drawn by a Kanban that holds only its dialogs
  const [leaf, setLeaf] = useState<{ id: string } | null>(null);
  // the Kanban's text search draws in the navigator's search slot
  const [searchSlot, setSearchSlot] = useState<HTMLElement | null>(null);
  // and the Jobs view's filter draws in the same section, above the run-pressure cards
  const [dgSlot, setDgSlot] = useState<HTMLElement | null>(null);
  // and its milestone outline draws in the outline slot below it, where Layers draw on the Star Map
  const [outlineSlot, setOutlineSlot] = useState<HTMLElement | null>(null);
  // and the Clusters view's Biggest blockers draw in the section the navigator holds for them
  const [blockersSlot, setBlockersSlot] = useState<HTMLElement | null>(null);
  const prefs = useSyncExternalStore(admin.subscribe, admin.get);
  // a bare address opens the view the Admin chose; one that names a view opens that
  const [chosen, setView] = useState<ViewName>(() =>
    viewOf(location.search, retired(location.pathname, location.hash) ? "star-map" : admin.get().opensOn),
  );
  // the Star Map is desktop-only: a phone width shows the Kanban in its place, and widening the page returns to what was chosen
  const phone = usePhone();
  const view = shownView(chosen, phone);
  // the navigator fills after the Board's first frame: it needs its width, not its contents. The Kanban marks that frame
  // itself, once its cards are in it
  const shell = useBoardDrawn(hud.tree !== null && view !== "kanban");
  // the Jobs page draws the jobs the board's stream holds once the page has asked for them
  const jobsData = hud.jobsRead ? hud.dagData : null;
  // the Star Map's renderer is built the first time it is wanted: a page that opened on another view holds none, and a page without a boot builds it on mounting
  // a first switch to the Star Map builds its renderer frames later, so it is timed from that renderer's first drawn frame
  const unbuilt = useRef<number | null>(null);
  const star = useCallback((): Renderer => {
    let r = renderer.current;
    if (!r) {
      // picking another view before that frame drops the timing
      const since = unbuilt.current,
        drew =
          since === null
            ? undefined
            : () => {
                if (unbuilt.current === since) timeToPaint("view_switch", since);
              };
      r = renderer.current = held
        ? held.star(drew)
        : makeRenderer(
            canvas.current!,
            store,
            { tip: tip.current!, panel: panel.current! },
            admin.get,
            drew,
            board.keeps,
          );
      if (!held) r.start();
    }
    return r;
  }, [held, store, admin, board]);
  const showStar = useCallback((on: boolean) => void (on ? star().show(true) : renderer.current?.show(false)), [star]);
  const pendingView = useRef(0),
    moved = useRef(false);
  const reveal = useCallback((next: ViewName, settled = false) => {
    const mounted = revealKept(next === "star-map" ? null : next);
    if (!mounted) return false;
    const off = next !== "star-map";
    canvas.current?.classList.toggle("off", off);
    // Hiding chrome must accompany a view that covers the map. Restoring idle chrome can wait for React ownership,
    // leaving the measured Star Map reveal to composite only the canvas and the outgoing kept surface.
    if (off || settled) {
      tip.current?.classList.toggle("off", off);
      panel.current?.classList.toggle("off", off);
      document.getElementById("crumb")?.classList.toggle("off", off);
    }
    if (off) renderer.current?.show(false);
    return true;
  }, []);
  const commitView = useCallback(
    (next: ViewName, url: () => string) => {
      cancelAnimationFrame(pendingView.current);
      let frames = REVEAL_SETTLE_FRAMES;
      const frame = () => {
        if (frames-- > 1) return void (pendingView.current = requestAnimationFrame(frame));
        history.replaceState(null, "", url()); // read now: the Star Map may have named the level it opened in these frames
        // a view opened and left inside the window leaves the page's view as it was, so its effects do not run: restore the settled chrome and the Star Map's frames here
        reveal(next, true);
        showStar(next === "star-map");
        setView(next);
      };
      pendingView.current = requestAnimationFrame(frame);
    },
    [reveal, showStar],
  );
  // the view lives in the address, so a reload or a shared link opens the same one
  const choose = useCallback(
    (target: ViewName) => {
      moved.current = true;
      const v = shownView(target, onPhone());
      const url = () => `${location.pathname}${viewSearch(location.search, v, admin.get().opensOn)}`;
      cancelAnimationFrame(pendingView.current);
      if (!reveal(v)) {
        history.replaceState(null, "", url());
        return void setView(v);
      }
      // The view shows now, opened in its own render the first time; page-wide React bookkeeping follows after the measured reveal frames.
      commitView(v, url);
    },
    [admin, commitView, reveal],
  );
  useEffect(() => () => cancelAnimationFrame(pendingView.current), []);
  // Clusters' first paint is timed from what asked for it: the reader's input, else the navigation (0); null drops it
  const clustersAsked = useRef<number | null>(0);
  const clustersPainted = useCallback((drew: boolean) => {
    const since = clustersAsked.current;
    clustersAsked.current = null;
    if (drew && since !== null) timeToPaint("clusters_paint", since);
  }, []);
  // a switch the reader asks for is timed from its input; following the server's "Opens on" is not one
  const showing = useRef(view);
  useLayoutEffect(() => void (showing.current = view), [view]);
  const pickView = useCallback(
    (target: ViewName) => {
      const next = shownView(target, onPhone());
      if (next !== showing.current) {
        showing.current = next;
        unbuilt.current = next === "star-map" && !renderer.current ? performance.now() : null;
        if (unbuilt.current === null) timeToPaint("view_switch");
        // picking another view before Clusters drew drops its first paint; once it drew, it says so no more
        clustersAsked.current = next === "clusters" ? performance.now() : null;
      }
      choose(target);
    },
    [choose],
  );
  // the server's "Opens on" arrives after the first frame: a bare address follows it unless a view was chosen meanwhile
  useEffect(() => {
    const first = chosen;
    void admin.loaded.then(() => {
      const bare =
        new URLSearchParams(location.search).get("view") === null && !retired(location.pathname, location.hash);
      if (bare && !moved.current && admin.get().opensOn !== first) choose(admin.get().opensOn);
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps -- once, against the view the page opened on
  }, []);
  // stable, so a stream event that changes nothing the Kanban shows does not draw it again
  const flyToLane = useCallback(
    (lane: string) => {
      pickView("star-map");
      star().go([...BOARD, { kind: "state", id: lane }]);
    },
    [pickView, star],
  );

  useEffect(() => {
    // a booted renderer outlives the page's tree: it was started before this mounted and is never stopped by it
    if (!held || held.renderer) star();
    // times are written at the source, so a new clock is a new subtitle and feed
    const refresh = () => (renderer.current ?? held?.feed)?.refresh();
    const unsubscribe = [admin.subscribe(refresh), board.subscribe(refresh)];
    return () => {
      unsubscribe.forEach((off) => off());
      if (!held) {
        renderer.current?.stop();
        renderer.current = null;
      }
    };
  }, [held, star, admin, board]);
  // declared after the renderer's effect, so the first run already reaches it
  useEffect(() => {
    reveal(view, true);
  }, [view, reveal]);
  useEffect(() => {
    showStar(view === "star-map");
  }, [view, showStar]);
  useEffect(() => (renderer.current ?? held?.feed)?.follow(boardView(view)), [view, held]);
  // a search counts each machine's tasks, so the Star Map reads those counts once one is typed
  const [searched, setSearched] = useState(false);
  useEffect(() => {
    if (searched && view === "star-map") renderer.current?.wantCounts();
  }, [searched, view]);
  // the Jobs view's jobs are read when it is first selected, by the stream a page without the Star Map runs; the renderer's stream reads them from the start
  useEffect(() => {
    if (view === "jobs" && !renderer.current) held?.feed?.wantJobs();
  }, [view, held]);

  const toneOf = useCallback((state: string) => roleOf(hud.roles, state), [hud.roles]);
  // the states that close a task: a link to one draws nothing, so a task moving into one changes the Clusters chart
  // null until the Board's roles arrive: a chart drawn before them would draw its Done tasks
  const closedStates = useMemo(
    () => (Object.keys(hud.roles).length ? [hud.roles.done, hud.roles.final].filter((s): s is string => !!s) : null),
    [hud.roles],
  );

  // a level from the navigator's search, the breadcrumb or the Star Map view opens on the Star Map, refitted when it is already the one shown
  const open = (p: Path) => {
    pickView("star-map");
    if (pathKey(p) === pathKey(hud.path)) star().fitView();
    else star().go(p);
  };

  return (
    <>
      {!held && <canvas ref={canvas} id="c" />}
      <Navigator
        shell={shell}
        hud={hud}
        view={view}
        phone={phone}
        slot={setSearchSlot}
        dgSlot={setDgSlot}
        outlineSlot={setOutlineSlot}
        blockersSlot={setBlockersSlot}
        choose={pickView}
        open={open}
        spot={(t) => renderer.current?.spot(t)}
        selectTask={(id) => renderer.current?.selectTask(id)}
        searched={setSearched}
      />
      <Crumb path={hud.path} states={hud.states} sources={hud.tree?.sources} open={open} off={view !== "star-map"} />
      {/* dagData arrives with the cards, after the tree: until then an empty list is not an empty board */}
      {view === "star-map" && hud.dagData !== null && hud.cards.length === 0 && (
        <section id="first-run" aria-label="Get started">
          <strong>No tasks yet.</strong> Create one:
          <code>board_create</code>
          <span>An agent usually calls this tool; you can too, or use New task on the Kanban.</span>
        </section>
      )}
      <Kept name="kanban" on={view === "kanban"}>
        <Suspense fallback={null}>
          <Kanban
            hud={hud}
            moves={moves}
            starts={starts}
            compact={upper(prefs.density) === "COMPACT"}
            clock={prefs.clock}
            searchSlot={searchSlot}
            outlineSlot={outlineSlot}
            starMap={flyToLane}
            records={held?.records}
          />
        </Suspense>
      </Kept>
      <Kept name="clusters" on={view === "clusters"}>
        <Suspense fallback={null}>
          <Clusters
            roleOf={toneOf}
            open={(id) => setLeaf({ id })}
            blockersSlot={blockersSlot}
            closed={closedStates}
            names={hud.names}
            painted={clustersPainted}
          />
          {leaf && (
            <Kanban
              modalOnly
              hud={hud}
              moves={moves}
              starts={starts}
              compact={false}
              clock={prefs.clock}
              searchSlot={null}
              outlineSlot={null}
              starMap={flyToLane}
              opening={leaf}
              records={held?.records}
            />
          )}
        </Suspense>
      </Kept>
      <Kept name="jobs" on={view === "jobs"}>
        <Suspense fallback={null}>
          <Dags data={jobsData} filterSlot={dgSlot} />
        </Suspense>
      </Kept>
      <Kept name="admin" on={view === "admin"}>
        <Suspense fallback={null}>
          <AdminPage store={admin} theme={theme} board={board} hud={hud} />
        </Suspense>
      </Kept>
      {!held && <div ref={tip} id="tip" />}
      {!held && <div ref={panel} id="panel" />}
    </>
  );
}

/** The navigator's frame is always there (the canvas starts at its edge); `shell` fills it. */
function Navigator({ shell, ...props }: { shell: boolean } & Parameters<typeof NavigatorBody>[0]) {
  const nav = useRef<HTMLElement>(null);
  // a scrolling Matches list stands its rows aside, so those passing under a still pointer light nothing on the canvas
  useScrollRest(nav, ".matches");
  // phone width: the navigator is hidden until the bar's More opens it as a sheet over the view; choosing a view or a search hit closes it
  const [sheet, setSheet] = useState(false);
  const shut =
    <A extends unknown[]>(fn: (...a: A) => void) =>
    (...a: A) => {
      setSheet(false);
      fn(...a);
    };
  useEffect(() => {
    if (!sheet) return;
    const key = (e: KeyboardEvent) => e.key === "Escape" && setSheet(false);
    addEventListener("keydown", key);
    return () => removeEventListener("keydown", key);
  }, [sheet]);
  // the Star Map's canvas ends above the bar and leaves its height from the first frame; it fits again whenever the text size resizes the bar
  const bar = useRef<HTMLElement>(null);
  useEffect(() => {
    const el = bar.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    // a page wider than the phone never draws the bar, so its height stays 0 and the renderer's own fit stands
    let fitted = 0;
    const watch = new ResizeObserver(() => {
      if (el.offsetHeight === fitted) return;
      fitted = el.offsetHeight;
      dispatchEvent(new Event("resize"));
    });
    watch.observe(el);
    return () => watch.disconnect();
  }, []);
  const { view, choose, open } = props;
  const tab = (v: ViewName, label: string, glyph: ReactNode, off = false) => (
    <button
      className={view === v ? "on" : undefined}
      aria-current={view === v ? "page" : undefined}
      title={off ? `${label} is desktop-only` : label}
      disabled={off}
      onClick={() => (v === "star-map" ? open(BOARD) : choose(v))}
    >
      {glyph}
      <span>{label}</span>
    </button>
  );
  return (
    <>
      <aside id="nav" ref={nav} className={sheet ? "sheet" : undefined}>
        {shell && (
          <NavigatorBody {...props} choose={shut(choose)} open={shut(open)} selectTask={shut(props.selectTask)} />
        )}
        <button className="pn-x" aria-label="Close the navigator" onClick={() => setSheet(false)}>
          ✕
        </button>
      </aside>
      {sheet && <div id="pn-scrim" onClick={() => setSheet(false)} />}
      {/* phone width: the bar along the bottom edge is the view switcher, since the navigator is hidden there */}
      <nav id="pnav" ref={bar} aria-label="Views">
        {tab(
          "star-map",
          "Star Map",
          <svg className="g" viewBox="0 0 24 24" width="16" height="16" aria-hidden="true">
            <circle cx="12" cy="12" r="5" fill="currentColor" stroke="none" />
            <ellipse cx="12" cy="12" rx="10.6" ry="3.9" transform="rotate(-28 12 12)" strokeWidth="1.5" />
            <circle cx="20.6" cy="3.6" r="1.1" fill="currentColor" stroke="none" />
          </svg>,
          props.phone,
        )}
        {tab(
          "kanban",
          "Kanban",
          <svg className="g kb" width="14" height="14" viewBox="0 0 12 12" aria-hidden="true">
            <rect x="1" y="1" width="2.5" height="10" rx=".6" />
            <rect x="4.75" y="1" width="2.5" height="7" rx=".6" />
            <rect x="8.5" y="1" width="2.5" height="4.5" rx=".6" />
          </svg>,
        )}
        {tab("clusters", "Clusters", <ClustersGlyph />, props.phone)}
        {tab(
          "jobs",
          "Jobs",
          <svg className="g dg" width="14" height="14" viewBox="0 0 12 12" aria-hidden="true">
            <path d="M2 9.5 5 3.2 8.6 5.4 10.4 2" />
            <circle cx="2" cy="9.5" r="1.3" />
            <circle cx="5" cy="3.2" r="1.3" />
            <circle cx="8.6" cy="5.4" r="1.1" />
            <circle cx="10.4" cy="2" r=".9" />
          </svg>,
        )}
        {tab(
          "admin",
          "Admin",
          <svg className="g" width="14" height="14" viewBox="0 0 12 12" aria-hidden="true">
            <circle cx="6" cy="6" r="1.8" />
            <path d="M6 .9v1.6M6 9.5v1.6M.9 6h1.6M9.5 6h1.6M2.4 2.4l1.1 1.1M8.5 8.5l1.1 1.1M2.4 9.6l1.1-1.1M8.5 3.5l1.1-1.1" />
          </svg>,
        )}
        <button
          className="more"
          aria-label="More: search, status and the rest of the navigator"
          aria-expanded={sheet}
          onClick={() => setSheet(true)}
        >
          <svg className="g" width="16" height="16" viewBox="0 0 16 16" aria-hidden="true">
            <path d="M2.5 4.5h11M2.5 8h11M2.5 11.5h11" />
          </svg>
          <span>More</span>
          <i className={`dot ${props.hud.live}`} />
        </button>
      </nav>
    </>
  );
}

/** The links to other pages the config names, which the server writes into the page. */
const outsideLinks = () => (globalThis as { __boot?: { links?: { text: string; url: string }[] } }).__boot?.links ?? [];

function NavigatorBody({
  hud,
  view,
  phone,
  slot,
  dgSlot,
  outlineSlot,
  blockersSlot,
  choose,
  open,
  spot,
  selectTask,
  searched,
}: {
  hud: HudState;
  view: ViewName;
  phone: boolean;
  slot: (el: HTMLElement | null) => void;
  dgSlot: (el: HTMLElement | null) => void;
  outlineSlot: (el: HTMLElement | null) => void;
  blockersSlot: (el: HTMLElement | null) => void;
  choose: (v: ViewName) => void;
  open: (p: Path) => void;
  spot: (target: Target | null) => void;
  selectTask: (id: string) => void;
  searched: (on: true) => void;
}) {
  const [{ query }, keep] = useFilters(STARMAP_PREFS_KEY, NO_STARMAP_FILTERS),
    setQuery = (v: string) => keep({ query: v });
  // the Leaderboard's ages move by the minute
  const [now, setNow] = useState(() => Date.now() / 1000);
  useEffect(() => {
    const tick = setInterval(() => setNow(Date.now() / 1000), 30_000);
    return () => clearInterval(tick);
  }, []);
  const searchBox = useRef<HTMLInputElement>(null);
  const statePath = (id: string): Path => [...BOARD, { kind: "state", id }];
  // a click drills into a sun or a machine, or pins a task on the Board
  const pick = (target: Target) => {
    spot(null);
    if (target.kind === "state") open(statePath(target.id));
    else if (target.kind === "machine") open(target.path);
    else selectTask(target.id);
  };
  const t = hud.tree,
    q = query.trim().toLowerCase();
  useEffect(() => {
    if (q) searched(true);
  }, [q, searched]);
  const hits =
    t && q
      ? search(q, { tree: t, states: hud.states, counts: hud.counts, hostCounts: hud.hostCounts, cards: hud.cards })
      : [];
  let body = null;
  if (t && q) {
    // Searching: a flat list of every sun, machine and task the query names, however deep. Hovering one lights it on the canvas.
    body = (
      <div className="kids" onMouseLeave={() => spot(null)}>
        <div className="lvl">Matches</div>
        {hits.length ? (
          hits.map((h) => {
            const key = `${h.target.kind}:${h.label}:${h.sub ?? ""}`,
              flow = h.target.kind === "machine" ? h.target.flow : undefined;
            const size =
              h.target.kind === "state" ? 10 : h.target.kind === "machine" ? (h.target.path.length > 3 ? 6 : 8) : 5;
            return (
              <button
                key={key}
                data-kind={h.target.kind}
                className={`node hit${flow && hud.moving.includes(flow) ? " live" : ""}`}
                title={h.sub ?? h.label}
                onMouseEnter={() => spot(h.target)}
                onClick={() => pick(h.target)}
              >
                <i className="g" style={{ width: size, height: size }} />
                <span className="t">
                  {h.label}
                  {h.sub && <small>{h.sub}</small>}
                </span>
                <span className="n">{h.count ?? ""}</span>
              </button>
            );
          })
        ) : (
          <div className="lvl">nothing matches</div>
        )}
      </div>
    );
  }
  return (
    <>
      <section className="head">
        <h1>StarPulse</h1>
        <div className="sub">
          <span className={`dot ${hud.live}`} />
          {hud.note || hud.stats}
        </div>
      </section>
      <section className="views">
        <h3>Views</h3>
        <button
          className={`node${view === "kanban" ? " on here" : ""}`}
          title="Kanban"
          onClick={() => choose("kanban")}
        >
          <svg className="g kb-glyph" width="12" height="12" viewBox="0 0 12 12" aria-hidden="true">
            <rect x="1" y="1" width="2.5" height="10" rx=".6" />
            <rect x="4.75" y="1" width="2.5" height="7" rx=".6" />
            <rect x="8.5" y="1" width="2.5" height="4.5" rx=".6" />
          </svg>
          <span className="t">Kanban</span>
          <span className="n">{boardCount(hud.cards, hud.roles) || ""}</span>
        </button>
        <button
          className={`node${view === "star-map" ? " on here" : ""}`}
          title={phone ? "Star Map is desktop-only" : "Star Map"}
          disabled={phone}
          onClick={() => open(BOARD)}
        >
          <i className="g orbit">
            <svg viewBox="0 0 24 24" width="14" height="14" aria-hidden="true">
              <circle cx="12" cy="12" r="5" fill="currentColor" />
              <ellipse
                cx="12"
                cy="12"
                rx="10.6"
                ry="3.9"
                transform="rotate(-28 12 12)"
                fill="none"
                stroke="currentColor"
                strokeWidth="1.5"
              />
              <circle cx="20.6" cy="3.6" r="1.1" fill="currentColor" />
            </svg>
          </i>
          <span className="t">Star Map</span>
          <span className="n" />
        </button>
        <button
          className={`node${view === "clusters" ? " on here" : ""}`}
          title={phone ? "Clusters is desktop-only" : "Clusters"}
          disabled={phone}
          onClick={() => choose("clusters")}
        >
          <ClustersGlyph />
          <span className="t">Clusters</span>
          <span className="n"></span>
        </button>
        <button className={`node${view === "jobs" ? " on here" : ""}`} title="Jobs" onClick={() => choose("jobs")}>
          <svg className="g dg-glyph" width="12" height="12" viewBox="0 0 12 12" aria-hidden="true">
            <path d="M2 9.5 5 3.2 8.6 5.4 10.4 2" />
            <circle cx="2" cy="9.5" r="1.3" />
            <circle cx="5" cy="3.2" r="1.3" />
            <circle cx="8.6" cy="5.4" r="1.1" />
            <circle cx="10.4" cy="2" r=".9" />
          </svg>
          <span className="t">Jobs</span>
          <span className="n">{hud.dags.length || ""}</span>
        </button>
        {outsideLinks().map(({ text, url }) => (
          <a
            key={`${text} ${url}`}
            className="node"
            href={url}
            target="_blank"
            rel="noreferrer"
            title={text}
            aria-label={`${text}, opens in a new tab`}
          >
            <span className="t">{text} ↗</span>
          </a>
        ))}
      </section>
      {view !== "admin" && view !== "clusters" && (
        <section className="away has-x search">
          {view === "kanban" ? (
            <div key="kb" ref={slot} />
          ) : view === "jobs" ? (
            <div key="dg" ref={dgSlot} />
          ) : (
            <>
              <input
                id="q"
                ref={searchBox}
                type="search"
                placeholder="search…"
                title="Search tasks, States and lifecycle machines"
                aria-label="Search tasks, States and lifecycle machines"
                autoComplete="off"
                value={query}
                onChange={(e) => {
                  setQuery(e.target.value);
                  spot(null);
                }}
                onKeyDown={(e) => {
                  if (e.key === "Escape") {
                    setQuery("");
                    spot(null);
                  }
                  // Enter takes the first match, as a click on it would
                  if (e.key === "Enter" && hits[0]) pick(hits[0].target);
                }}
              />
              <SearchClear
                input={searchBox}
                value={query}
                clear={() => {
                  setQuery("");
                  spot(null);
                }}
              />
            </>
          )}
        </section>
      )}
      {view === "kanban" && <section className="away outline" ref={outlineSlot} />}
      {view === "clusters" && <section className="away leaderboard" ref={blockersSlot} />}
      {view === "jobs" && <Queues pools={hud.pools} />}
      {view === "star-map" &&
        (body ? (
          <section className="away matches">{body}</section>
        ) : (
          <Leaderboard tasks={hud.cards} roles={hud.roles} now={now} open={selectTask} />
        ))}
      <section className="views admin-sec">
        <button className={`node${view === "admin" ? " on here" : ""}`} title="Admin" onClick={() => choose("admin")}>
          <svg className="g admin-glyph" width="12" height="12" viewBox="0 0 12 12" aria-hidden="true">
            <circle cx="6" cy="6" r="1.8" />
            <path d="M6 .9v1.6M6 9.5v1.6M.9 6h1.6M9.5 6h1.6M2.4 2.4l1.1 1.1M8.5 8.5l1.1 1.1M2.4 9.6l1.1-1.1M8.5 3.5l1.1-1.1" />
          </svg>
          <span className="t">Admin</span>
          <span className="n" />
        </button>
      </section>
    </>
  );
}
