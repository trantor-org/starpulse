// The navigator's view of a DAG's fan-out: every concurrency pool's load.
import { poolRows } from "./fanoutModel";
import { Card } from "../../shared/Card";
import type { Pool } from "../../api";

/** The navigator's Queues card: each pool's running runs against its cap with any waiting, and a meter that turns red when it is full. It says so when the adapter reports no pools. */
export function Queues({ pools }: { pools: Pool[] | undefined }) {
  const rows = poolRows(pools);
  return (
    <Card title="Queues" id="queues">
      {rows.length ? (
        rows.map((pool) => (
          <div
            key={pool.name}
            className={["q", pool.full ? "full" : pool.busy && "busy"].filter(Boolean).join(" ")}
            title={pool.name}
          >
            <div className="r">
              <span>{pool.label}</span>
              <b>
                {pool.count}
                {pool.queued && ` ${pool.queued}`}
              </b>
            </div>
            <div className="m">
              <i style={{ width: `${pool.pct}%` }} />
            </div>
          </div>
        ))
      ) : (
        <div className="none">no pools</div>
      )}
    </Card>
  );
}
