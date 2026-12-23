// What a DAG's fan-out adds to the navigator: its rows of concurrency pools, read from the runs contract's `pools`, never a simulation.
import type { Pool } from "../../api";

const bare = (name: string) => name.slice(name.indexOf("/") + 1);

/** The names as drawn: bare, unless another instance runs one by the same bare name. */
const labelled = (names: string[]): string[] => {
  const count = new Map<string, number>();
  for (const n of names) count.set(bare(n), (count.get(bare(n)) ?? 0) + 1);
  return names.map((n) => (count.get(bare(n)) === 1 ? bare(n) : n));
};

/** One pool as the navigator draws it. */
export interface PoolRow {
  name: string;
  label: string;
  /** `running/cap`. */
  count: string;
  /** `+queued` while runs wait, else empty. */
  queued: string;
  /** Running at its cap: drawn red. */
  full: boolean;
  /** Something runs: drawn in the activity colour. */
  busy: boolean;
  /** The meter's fill, 0 to 100. */
  pct: number;
}

export function poolRows(pools: Pool[] | undefined): PoolRow[] {
  const list = pools ?? [],
    labels = labelled(list.map((p) => p.name));
  return list.map((pool, i) => ({
    name: pool.name,
    label: labels[i],
    count: `${pool.running}/${pool.cap}`,
    queued: pool.queued ? `+${pool.queued}` : "",
    full: pool.cap > 0 && pool.running >= pool.cap,
    busy: pool.running > 0,
    pct: pool.cap > 0 ? Math.min(100, (pool.running / pool.cap) * 100) : 0,
  }));
}
