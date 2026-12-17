// The Clusters view: the linked open tasks as a star chart of nested cells, read from the server's View model and drawn as sent.
// The page holds only where the operator has drilled to and what the pointer is on. It follows the Tasks stream from the model's position: a link or
// open-state change reads the model again and the chart animates to it, a lane move recolours a star in place, and a 410 REREAD reads again.
import { useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { readClusters } from "../../api/clusters";
import { followEvents } from "../../api/subscribe";
import { retryWait } from "../../api/retry";
import type { ClusterCell, ClustersModel, TaskChange } from "../../api";
import { ClusterTip, type Action } from "./ClusterTip";
import { ClustersBlockers } from "./ClustersBlockers";
import { ClustersChart } from "./ClustersChart";
import { ClustersCrumb } from "./ClustersCrumb";
import { blockersOf, cellsOf, reactionOf, recoloured, scopeOf, survivors, type Stage, type Trail } from "./clustersModel";
import { frameOf, useMorph } from "./morph";

const HINT = "hover a task: the cells it waits on tint with a solid edge, the cells it holds with a dashed edge · ";

/** The size of the box `el` fills, kept as it resizes. */
function useStage(el: React.RefObject<HTMLElement | null>): Stage {
  const [stage, setStage] = useState<Stage>({ w: 1000, h: 700 });
  useEffect(() => {
    const node = el.current;
    if (!node) return;
    const measure = () => {
      const { width, height } = node.getBoundingClientRect();
      if (width > 0 && height > 0) setStage((s) => (s.w === width && s.h === height ? s : { w: width, h: height }));
    };
    measure();
    const watch = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(measure);
    watch?.observe(node);
    return () => watch?.disconnect();
  }, [el]);
  return stage;
}

const NONE: Record<string, string> = {};

/** `blockersSlot` is the navigator's section, where Biggest blockers draws for the scope drilled to; `closed` are the states that close a task and `names` the label of each state, for a lane move the stream shows. */
export function Clusters({ roleOf, open, blockersSlot = null, closed = [], names = NONE }: {
  roleOf: (state: string) => string | undefined; open: (id: string) => void; blockersSlot?: HTMLElement | null; closed?: readonly string[]; names?: Record<string, string>;
}) {
  const [read, setRead] = useState<{ model: ClustersModel; epoch: number } | null>(null);
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [trail, setTrail] = useState<Trail>([]);
  const [tip, setTip] = useState<{ id: string; x: number; y: number } | null>(null);
  const [row, setRow] = useState<string | null>(null);
  const main = useRef<HTMLElement>(null);
  const stage = useStage(main);
  const lanes = useRef({ closed, names });
  useEffect(() => { lanes.current = { closed, names }; });
  useEffect(() => {
    let over = false, busy = false, again = true, at = 0, seen = 0, wanted = 0, lost = 0, held: ClustersModel | null = null, stream: { close(): void } | null = null, timer: ReturnType<typeof setTimeout> | undefined;
    const follow = () => { stream = followEvents<TaskChange>(`/api/tasks?from=${Math.max(at, seen)}`, { change, end }); };
    // one read at a time; a change that lands during it is read for again only when the read did not already cover its position
    const pull = async () => {
      if (busy) return;
      busy = true;
      try {
        while (again) {
          again = false;
          wanted = 0;
          const r = await readClusters().catch(() => null);
          if (over) return;
          if (!r) {
            // a chart already drawn stays, and the read is tried again after the wait that grows to a cap; a first read that fails waits for Retry
            if (!held) return setFailed(true);
            again = true;
            timer = setTimeout(pull, retryWait(++lost));
            return;
          }
          at = r.position;
          again = wanted > at;
          held = r.model;
          setFailed(false);
          setTrail((t) => survivors(r.model, t));
          setRead((p) => ({ model: r.model, epoch: (p?.epoch ?? 0) + 1 }));
          if (!stream) follow();
        }
      } finally {
        busy = false;
      }
    };
    const change = (c: TaskChange) => {
      lost = 0;
      seen = Math.max(seen, c.position);
      if (!held || c.position <= at) return;
      const found = reactionOf(cellsOf(held), c, lanes.current.closed);
      if (found === "reread") {
        wanted = Math.max(wanted, c.position);
        if (!busy) {
          again = true;
          void pull();
        }
      } else if (found) {
        wanted = Math.max(wanted, c.position); // a read in flight that began before it would otherwise replace the recolour
        const next = recoloured(held, found.id, found.state, lanes.current.names[found.state] ?? found.state);
        held = next;
        setRead((p) => p && { ...p, model: next });
      }
    };
    // a position the server no longer holds is read again at once; a stream that closed is followed again from the last position it sent, after a wait that grows to a cap
    const end = (why: "closed" | "reread") => {
      stream = null;
      if (why === "reread") {
        again = true;
        void pull();
      } else timer = setTimeout(() => !over && !stream && follow(), retryWait(++lost));
    };
    void pull();
    return () => { over = true; stream?.close(); clearTimeout(timer); };
  }, [attempt]);
  const model = read?.model ?? null;
  const scope = useMemo(() => (model ? scopeOf(model, trail) : null), [model, trail]);
  const frame = useMorph(useMemo(() => (model && scope ? frameOf(model, scope) : null), [model, scope]), read?.epoch ?? 0);
  const tipCell = (tip && scope?.all.get(tip.id)?.cell) || null;
  // the pointer on a cell or on a Biggest blockers row lights the same chain
  const lit = tipCell ?? (row === null ? null : scope?.all.get(row)?.cell ?? null);
  const hover = useMemo(() => ({ id: lit?.id ?? null, up: new Set(lit?.upstream), down: new Set(lit?.downstream) }), [lit]);
  const go = (to: Trail) => { setTip(null); setRow(null); setTrail(to); };
  // a drill into a task draws its tasks as a new circle, so a task whose tasks the scope already draws alone (the task drilled into, or a sector's only root) opens instead
  const drills = (cell: ClusterCell) => {
    const shown = scope?.cell ?? (scope?.sector?.roots.length === 1 ? scope.sector.roots[0] : null);
    return cell.children.length > 0 && cell.id !== shown?.id;
  };
  const action = (cell: ClusterCell): Action => (!scope?.sector ? "open this sector" : drills(cell) ? { drill: cell.held } : "open the task");
  const click = (cell: ClusterCell) => {
    if (!scope) return;
    if (!scope.sector) go([scope.all.get(cell.id)!.sector.id]);
    else if (drills(cell)) go([...trail, cell.id]);
    else { setTip(null); open(cell.id); }
  };
  const empty = model !== null && model.sectors.length === 0;
  return (
    <main id="cl" ref={main} onContextMenu={(e) => { e.preventDefault(); go(trail.slice(0, -1)); }}>
      {model && scope && frame && !empty && (
        <>
          <ClustersCrumb model={model} scope={scope} trail={trail} go={go} />
          <ClustersChart model={model} scope={scope} frame={frame} stage={stage} roleOf={roleOf} hover={hover}
            on={{ enter: (cell, e) => setTip({ id: cell.id, x: e.clientX, y: e.clientY }), move: (e) => setTip((t) => t && { ...t, x: e.clientX, y: e.clientY }), leave: () => setTip(null), click }} />
          <div id="cl-hint">{HINT}{scope.sector ? "click to drill in · right click to drill out · a task that holds nothing opens" : "click a sector to drill in"}</div>
          {blockersSlot && createPortal(<ClustersBlockers rows={blockersOf(model, scope)} light={setRow} open={(id) => { setTip(null); open(id); }} />, blockersSlot)}
          {tip && tipCell && <ClusterTip cell={tipCell} at={tip} action={action(tipCell)} tone={roleOf(tipCell.state)} />}
        </>
      )}
      {empty && <div className="cl-note">No open task links to another yet.</div>}
      {failed && <div className="cl-note" role="alert">The Clusters could not be read. <button type="button" onClick={() => { setFailed(false); setAttempt((n) => n + 1); }}>Retry</button></div>}
    </main>
  );
}
