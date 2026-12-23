import type { ClustersModel } from "../../api";

/**
 * The navigator's Biggest blockers: the model's ranking for the scope, each a row of id, tasks held and a bar against the top row, in the Star Map
 * Leaderboard's styling and with no description. The pointer on a row lights its chain in the chart; a click or Enter opens the task.
 */
export function ClustersBlockers({
  rows,
  light,
  open,
}: {
  rows: ClustersModel["blockers"];
  light: (id: string | null) => void;
  open: (id: string) => void;
}) {
  if (!rows.length) return null;
  return (
    <>
      <h3>
        Biggest blockers<span className="sub">tasks held</span>
      </h3>
      {rows.map((r) => (
        <button
          key={r.id}
          type="button"
          className="lb-row"
          onClick={() => open(r.id)}
          onPointerEnter={() => light(r.id)}
          onPointerLeave={() => light(null)}
          onFocus={() => light(r.id)}
          onBlur={() => light(null)}
        >
          <span className="id">{r.id}</span>
          <span className="w">{r.held}</span>
          <span className="bar">
            <i style={{ width: `${(100 * r.held) / rows[0].held}%` }} />
          </span>
        </button>
      ))}
    </>
  );
}
