import type { ClustersModel } from "../../api";
import { numberOf, sectorName, type Scope, type Trail } from "./clustersModel";

/** Where the operator is, board › sector › task: every step before the last goes back to it, and what the current one holds follows in muted text. */
export function ClustersCrumb({
  model,
  scope,
  trail,
  go,
}: {
  model: ClustersModel;
  scope: Scope;
  trail: Trail;
  go: (to: Trail) => void;
}) {
  const steps = trail.map((id, i) => ({
    text: i === 0 && scope.sector ? sectorName(scope.sector) : numberOf(id),
    to: trail.slice(0, i + 1),
  }));
  const note = scope.cell
    ? `${scope.cell.count} tasks`
    : scope.sector
      ? `${scope.sector.count} tasks · roots ${scope.sector.roots.map((r) => numberOf(r.id)).join(", ")}`
      : `${model.open} open · ${model.linked} linked`;
  const link = (text: string, to: Trail) => (
    <button key={to.join("/")} type="button" className="up" onClick={() => go(to)}>
      {text}
    </button>
  );
  return (
    <nav id="cl-crumb" aria-label="Clusters path">
      {steps.length ? link("Clusters", []) : <span className="here">Clusters</span>}
      {steps.map((s, i) => (
        <span key={s.to.join("/")}>
          {" "}
          › {i < steps.length - 1 ? link(s.text, s.to) : <span className="here">{s.text}</span>}
        </span>
      ))}
      <span className="note">{note}</span>
    </nav>
  );
}
