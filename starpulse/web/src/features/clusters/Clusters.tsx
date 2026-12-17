// The Clusters view: the linked open tasks as a star chart of nested cells, read once from the server's View model and drawn as sent.
// The page holds only where the operator has drilled to and what the pointer is on.
import { useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { readClusters } from "../../api/clusters";
import type { ClusterCell, ClustersModel } from "../../api";
import { ClusterTip, type Action } from "./ClusterTip";
import { ClustersBlockers } from "./ClustersBlockers";
import { ClustersChart } from "./ClustersChart";
import { ClustersCrumb } from "./ClustersCrumb";
import { blockersOf, scopeOf, type Stage, type Trail } from "./clustersModel";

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

/** `blockersSlot` is the navigator's section, where Biggest blockers draws for the scope drilled to. */
export function Clusters({ roleOf, open, blockersSlot = null }: { roleOf: (state: string) => string | undefined; open: (id: string) => void; blockersSlot?: HTMLElement | null }) {
  const [read, setRead] = useState<ClustersModel | "failed" | null>(null);
  const [attempt, setAttempt] = useState(0);
  const [trail, setTrail] = useState<Trail>([]);
  const [tip, setTip] = useState<{ cell: ClusterCell; x: number; y: number } | null>(null);
  const [row, setRow] = useState<string | null>(null);
  const main = useRef<HTMLElement>(null);
  const stage = useStage(main);
  useEffect(() => {
    let current = true;
    readClusters().then((r) => current && setRead(r ? r.model : "failed"), () => current && setRead("failed"));
    return () => { current = false; };
  }, [attempt]);
  const model = typeof read === "object" && read ? read : null;
  const scope = useMemo(() => (model ? scopeOf(model, trail) : null), [model, trail]);
  // the pointer on a cell or on a Biggest blockers row lights the same chain
  const lit = tip?.cell ?? (row === null ? null : scope?.all.get(row)?.cell ?? null);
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
      {model && scope && !empty && (
        <>
          <ClustersCrumb model={model} scope={scope} trail={trail} go={go} />
          <ClustersChart model={model} scope={scope} stage={stage} roleOf={roleOf} hover={hover}
            on={{ enter: (cell, e) => setTip({ cell, x: e.clientX, y: e.clientY }), move: (e) => setTip((t) => t && { ...t, x: e.clientX, y: e.clientY }), leave: () => setTip(null), click }} />
          <div id="cl-hint">{HINT}{scope.sector ? "click to drill in · right click to drill out · a task that holds nothing opens" : "click a sector to drill in"}</div>
          {blockersSlot && createPortal(<ClustersBlockers rows={blockersOf(model, scope)} light={setRow} open={(id) => { setTip(null); open(id); }} />, blockersSlot)}
          {tip && <ClusterTip cell={tip.cell} at={tip} action={action(tip.cell)} tone={roleOf(tip.cell.state)} />}
        </>
      )}
      {empty && <div className="cl-note">No open task links to another yet.</div>}
      {read === "failed" && <div className="cl-note" role="alert">The Clusters could not be read. <button type="button" onClick={() => { setRead(null); setAttempt((n) => n + 1); }}>Retry</button></div>}
    </main>
  );
}
