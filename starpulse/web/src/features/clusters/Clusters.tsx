// The Clusters view: the linked open tasks as a star chart of nested cells, derived in the page from `GET /api/v1/tasks`.
// It follows the Tasks stream from the list's position: a change to what the chart reads of a task is derived again, so a link or
// open-state change animates to the new layout, a lane move recolours a star in place, and a 410 REREAD reads the list again.
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { clusterTaskOf, clustersStreamUrl, readKeys, readTasks } from "../../api/clusters";
import { followEvents } from "../../api/subscribe";
import { retryWait } from "../../api/retry";
import { milestoneKey } from "../../api/v1";
import type { ClusterCell, TaskChangeV1 } from "../../api";
import { ClusterTip, type Action } from "./ClusterTip";
import { ClustersBlockers } from "./ClustersBlockers";
import { ClustersChart } from "./ClustersChart";
import { ClustersCrumb } from "./ClustersCrumb";
import { blockersOf, scopeOf, survivors, type Stage, type Trail } from "./clustersModel";
import type { ClusterTask } from "./foldClusters";
import { pageModels } from "./pageModel";
import { frameOf, useMorph } from "./morph";

const HINT = "hover a task: the cells it waits on tint with a solid edge, the cells it holds with a dashed edge · ";

/** The size of the box `el` fills, the page's text size and the height of the `hint` line, kept as any of them changes. */
function useStage(el: React.RefObject<HTMLElement | null>, hint: HTMLElement | null): Stage {
  const [stage, setStage] = useState<Stage>({ w: 1000, h: 700, fs: 1, hint: 0 });
  useEffect(() => {
    const node = el.current;
    if (!node) return;
    const root = document.documentElement;
    const measure = () => {
      const { width, height } = node.getBoundingClientRect(),
        fs = parseFloat(root.style.getPropertyValue("--fs")) || 1,
        line = hint?.getBoundingClientRect().height ?? 0;
      setStage((s) => {
        const [w, h] = width > 0 && height > 0 ? [width, height] : [s.w, s.h];
        return s.w === w && s.h === h && s.fs === fs && s.hint === line ? s : { w, h, fs, hint: line };
      });
    };
    measure();
    const watch = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(measure);
    watch?.observe(node);
    if (hint) watch?.observe(hint);
    const text = new MutationObserver(measure);
    text.observe(root, { attributes: true, attributeFilter: ["style"] });
    return () => {
      watch?.disconnect();
      text.disconnect();
    };
  }, [el, hint]);
  return stage;
}

const NONE: Record<string, string> = {};

/** `blockersSlot` is the navigator's section, where Biggest blockers draws for the scope drilled to; `closed` are the states that close a task, null until the Board's roles are known, and `names` the label of each state. `painted` is told when the chart, or its note that nothing links, is first drawn (true), or its read failed (false). */
export function Clusters({
  roleOf,
  open,
  blockersSlot = null,
  closed = [],
  names = NONE,
  painted,
}: {
  roleOf: (state: string) => string | undefined;
  open: (id: string) => void;
  blockersSlot?: HTMLElement | null;
  closed?: readonly string[] | null;
  names?: Record<string, string>;
  painted?: (drew: boolean) => void;
}) {
  const [read, setRead] = useState<{ tasks: ClusterTask[]; epoch: number } | null>(null);
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [drilled, setTrail] = useState<Trail>([]);
  const [tip, setTip] = useState<{ id: string; x: number; y: number } | null>(null);
  const [row, setRow] = useState<string | null>(null);
  const [derive] = useState(pageModels);
  const main = useRef<HTMLElement>(null);
  const [hint, setHint] = useState<HTMLElement | null>(null);
  const stage = useStage(main, hint);
  useEffect(() => {
    let over = false,
      at = 0,
      lost = 0,
      held: Map<string, ClusterTask> | null = null,
      stream: { close(): void } | null = null,
      timer: ReturnType<typeof setTimeout> | undefined;
    // `held` is by the UUID a change names a task by, its milestone too: the chart names both by key
    const publish = () => {
      const tasks = [...held!.values()].map((t) => ({
        ...t,
        milestone: (t.milestone && milestoneKey(t.milestone)) || null,
      }));
      setRead((p) => ({ tasks, epoch: (p?.epoch ?? 0) + 1 }));
    };
    const follow = () => {
      stream = followEvents<TaskChangeV1>(clustersStreamUrl(at), { change, end });
    };
    const pull = async () => {
      const list = await readTasks().catch(() => null);
      if (over) return;
      if (!list) {
        // a chart already drawn stays, and the read is tried again after the wait that grows to a cap; a first read that fails waits for Retry
        if (!held) return setFailed(true);
        timer = setTimeout(pull, retryWait(++lost));
        return;
      }
      at = list.position;
      held = new Map(list.items.map((t) => [t.id, clusterTaskOf(t)]));
      setFailed(false);
      publish();
      follow();
    };
    const change = ({ position, id, event, card }: TaskChangeV1) => {
      lost = 0;
      at = Math.max(at, position);
      if (event) return; // a machine move carries no card
      if (!card) {
        if (held!.delete(id)) publish();
        return;
      }
      const next = clusterTaskOf(card),
        was = held!.get(id);
      // a milestone not yet read is asked before the chart draws it; a refused read draws it unnamed, and the next change asks again
      const keyed = readKeys([card.milestoneId]);
      if (!keyed && was && JSON.stringify(was) === JSON.stringify(next)) return;
      held!.set(id, next);
      if (keyed) void keyed.catch(() => {}).then(() => !over && publish());
      else publish();
    };
    // a position the server no longer holds is read again at once; a stream that closed is followed again from the last position it sent, after a wait that grows to a cap
    const end = (why: "closed" | "reread") => {
      stream = null;
      if (why === "reread") void pull();
      else timer = setTimeout(() => !over && !stream && follow(), retryWait(++lost));
    };
    void pull();
    return () => {
      over = true;
      stream?.close();
      clearTimeout(timer);
    };
  }, [attempt]);
  // the Board's roles and names arrive as new objects with each snapshot; only a changed value derives again
  const known = JSON.stringify([closed, names]);
  const model = useMemo(
    () => (read && closed ? derive(read.tasks, names, closed) : null),
    // eslint-disable-next-line react-hooks/exhaustive-deps -- `known` is the value of `closed` and `names`
    [derive, read, known],
  );
  // a drill whose end the model no longer holds falls back to its nearest surviving parent, and stays there
  const trail = useMemo(() => (model ? survivors(model, drilled) : drilled), [model, drilled]);
  if (trail !== drilled) setTrail(trail);
  const scope = useMemo(() => (model ? scopeOf(model, trail) : null), [model, trail]);
  const frame = useMorph(
    useMemo(() => (model && scope ? frameOf(model, scope) : null), [model, scope]),
    read?.epoch ?? 0,
  );
  const tipCell = (tip && scope?.all.get(tip.id)?.cell) || null;
  // the pointer on a cell or on a Biggest blockers row lights the same chain
  const lit = tipCell ?? (row === null ? null : (scope?.all.get(row)?.cell ?? null));
  const hover = useMemo(
    () => ({ id: lit?.id ?? null, up: new Set(lit?.upstream), down: new Set(lit?.downstream) }),
    [lit],
  );
  const go = (to: Trail) => {
    setTip(null);
    setRow(null);
    setTrail(to);
  };
  // a drill into a task draws its tasks as a new circle, so a task whose tasks the scope already draws alone (the task drilled into, or a sector's only root) opens instead
  const drills = (cell: ClusterCell) => {
    const shown = scope?.cell ?? (scope?.sector?.roots.length === 1 ? scope.sector.roots[0] : null);
    return cell.children.length > 0 && cell.id !== shown?.id;
  };
  const action = (cell: ClusterCell): Action =>
    !scope?.sector ? "open this sector" : drills(cell) ? { drill: cell.held } : "open the task";
  const click = (cell: ClusterCell) => {
    if (!scope) return;
    if (!scope.sector) go([scope.all.get(cell.id)!.sector.id]);
    else if (drills(cell)) go([...trail, cell.id]);
    else {
      setTip(null);
      open(cell.id);
    }
  };
  const empty = model !== null && model.sectors.length === 0;
  const drew = empty || !!(model && scope && frame);
  // before the browser paints this commit, so the second frame from here is the one after it
  useLayoutEffect(() => {
    if (drew || failed) painted?.(drew);
  }, [drew, failed, painted]);
  return (
    <main
      id="cl"
      ref={main}
      onContextMenu={(e) => {
        e.preventDefault();
        go(trail.slice(0, -1));
      }}
    >
      {model && scope && frame && !empty && (
        <>
          <ClustersCrumb model={model} scope={scope} trail={trail} go={go} />
          <ClustersChart
            model={model}
            scope={scope}
            frame={frame}
            stage={stage}
            roleOf={roleOf}
            hover={hover}
            on={{
              enter: (cell, e) => setTip({ id: cell.id, x: e.clientX, y: e.clientY }),
              move: (e) => setTip((t) => t && { ...t, x: e.clientX, y: e.clientY }),
              leave: () => setTip(null),
              click,
            }}
          />
          <div id="cl-hint" ref={setHint}>
            {HINT}
            {scope.sector
              ? "click to drill in · right click to drill out · a task that holds nothing opens"
              : "click a sector to drill in"}
          </div>
          {blockersSlot &&
            createPortal(
              <ClustersBlockers
                rows={blockersOf(model, scope)}
                light={setRow}
                open={(id) => {
                  setTip(null);
                  open(id);
                }}
              />,
              blockersSlot,
            )}
          {tip && tipCell && (
            <ClusterTip cell={tipCell} at={tip} action={action(tipCell)} tone={roleOf(tipCell.state)} />
          )}
        </>
      )}
      {empty && <div className="cl-note">No open task links to another yet.</div>}
      {failed && (
        <div className="cl-note" role="alert">
          The Clusters could not be read.{" "}
          <button
            type="button"
            onClick={() => {
              setFailed(false);
              setAttempt((n) => n + 1);
            }}
          >
            Retry
          </button>
        </div>
      )}
    </main>
  );
}
