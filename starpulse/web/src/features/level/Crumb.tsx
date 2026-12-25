// The canvas breadcrumb: where the Star Map is drilled (Board › In Progress › Build › Doc Audit), plain text
// at the map's top-left. The current level is text; every level above it backs the map out to it.
import { Fragment } from "react";
import type { BoardState } from "../../render/hud";
import { levelKey, pathKey, phaseOf, type Path } from "../../render/levels";

const ACRONYMS = ["ci", "cr", "qa", "ui"];
/** A machine's flow as a name: `review-fix` is Review Fix, `qa` is QA. */
const titled = (flow: string) =>
  flow
    .replace(/[^-]+/g, (w) => (ACRONYMS.includes(w) ? w.toUpperCase() : w[0].toUpperCase() + w.slice(1)))
    .replace(/-/g, " ");

/** A level's name: a phase and a skill under it by the name its sun carries, and any other machine by its flow's. */
const name = (path: Path, i: number, states: BoardState[], names: Record<string, string>) => {
  const l = path[i];
  if (l.kind === "board") return "Board";
  if (l.kind === "state") return states.find((s) => s.id === l.id)?.name ?? l.id;
  const key = levelKey(l);
  return (phaseOf(path.slice(0, i + 1)) && names[key]) || titled(key);
};

/** One entry per drilled level: its name and the path down to it. */
export const crumbs = (path: Path, states: BoardState[], names: Record<string, string> = {}) =>
  path.map((_, i) => ({ label: name(path, i, states, names), path: path.slice(0, i + 1) }));

export function Crumb({
  path,
  states,
  sources,
  names,
  open,
  off = false,
}: {
  path: Path;
  states: BoardState[];
  sources?: Record<string, string>;
  names?: Record<string, string>;
  open: (p: Path) => void;
  off?: boolean;
}) {
  const levels = crumbs(path, states, names);
  // a mapped machine names its source after it, in blue
  const named = (i: number) => {
    const l = path[i],
      src = l.kind === "machine" ? sources?.[l.flow] : undefined;
    return (
      <>
        {levels[i].label}
        {src && <span className="src" data-src={src} title={`mapped from ${src}`} />}
      </>
    );
  };
  return (
    <nav id="crumb" className={off ? "off" : undefined} aria-label="Where the map is drilled">
      {levels.map((c, i) => (
        <Fragment key={pathKey(c.path)}>
          {i > 0 && (
            <span className="sep" aria-hidden="true">
              ›
            </span>
          )}
          {i === levels.length - 1 ? (
            <span className="here" aria-current="location">
              {named(i)}
            </span>
          ) : (
            <button type="button" onClick={() => open(c.path)}>
              {named(i)}
            </button>
          )}
        </Fragment>
      ))}
    </nav>
  );
}
