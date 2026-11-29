// The two places the navigator and the right rail show a DAG's fan-out: every concurrency pool's load, and the Recent feed's lines.
import { poolRows } from "./fanoutModel";
import type { FeedLine } from "../../render/hud";
import { Card } from "../../shared/Card";
import type { Pool } from "../../api";

/** The navigator's Queues card: each pool's running runs against its cap with any waiting, and a meter that turns red when it is full. It says so when the adapter reports no pools. */
export function Queues({ pools }: { pools: Pool[] | undefined }) {
  const rows = poolRows(pools);
  return (
    <Card title="Queues" id="queues">
      {rows.length ? rows.map((pool) => (
        <div key={pool.name} className={["q", pool.full ? "full" : pool.busy && "busy"].filter(Boolean).join(" ")} title={pool.name}>
          <div className="r">
            <span>{pool.label}</span>
            <b>{pool.count}{pool.queued && ` ${pool.queued}`}</b>
          </div>
          <div className="m"><i style={{ width: `${pool.pct}%` }} /></div>
        </div>
      )) : <div className="none">no pools</div>}
    </Card>
  );
}

/** How many lines of `lineHeight` a box `height` tall shows whole: the Recent feed keeps only those. */
export const linesThatFit = (height: number, lineHeight: number) => (lineHeight > 0 ? Math.max(0, Math.floor(height / lineHeight)) : 0);

/**
 * The Recent feed: a move or a run's line each, only its time and the task or DAG it is about, a run's name coloured by its outcome, and a line born after the page's first read flashing once as it mounts.
 * A line the view `can` light reports its hover to `spot` and its click to `pick`; `note` says on the hovered line why the view does not show it.
 */
export function FeedLines({ lines, can, spot, pick, note }: {
  lines: FeedLine[]; can?: (l: FeedLine) => boolean; spot?: (l: FeedLine | null) => void; pick?: (l: FeedLine) => void;
  note?: { key: string; text: string } | null;
}) {
  return (
    <>
      {lines.map((f) => {
        const go = !!(can?.(f) && spot && pick), cls = [f.fresh && "new", go && "go"].filter(Boolean).join(" ");
        return (
          <div key={f.key + f.at} className={cls || undefined}
            onPointerEnter={go ? () => spot!(f) : undefined} onPointerLeave={go ? () => spot!(null) : undefined} onClick={go ? () => pick!(f) : undefined}>
            <em>{f.time}</em> {f.count && <><i>×{f.count}</i>{" "}</>}<b className={f.tone}>{f.who}</b>
            {go && note?.key === f.key && <span className="why">{note.text}</span>}
          </div>
        );
      })}
    </>
  );
}
