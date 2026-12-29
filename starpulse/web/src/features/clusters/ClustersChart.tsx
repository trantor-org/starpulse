import { useMemo } from "react";
import type { ClusterCell, ClustersModel } from "../../api";
import {
  circleOf,
  middle,
  numberOf,
  ownOf,
  sectorName,
  type Placed,
  type Point,
  type Scope,
  type Stage,
} from "./clustersModel";
import { innerName, numberBox, numberFits, reachesRim, rimNames } from "./sectorNames";
import type { Frame } from "./morph";

/** The tokens a sector's hue is taken from, in the order the sectors come; an incident sector is drawn in `--fail`. */
const HUES = ["--waits", "--phase", "--agent", "--ready", "--released", "--hold", "--run"];
const hueOf = ({ sector, hue }: Pick<Placed, "sector" | "hue">) =>
  `var(${sector.incident ? "--fail" : HUES[hue % HUES.length]})`;
const tint = (p: Pick<Placed, "sector" | "hue">) => ({ "--hue": hueOf(p) }) as React.CSSProperties;

/** The sky's stars, a fixed scatter over the stage so a redraw never moves one. */
function sky(stage: Stage) {
  let x = 3;
  const next = () => (x = (x * 16807) % 2147483647) / 2147483647;
  return Array.from({ length: 260 }, (_, i) => ({
    i,
    x: next() * stage.w,
    y: next() * stage.h,
    r: next() < 0.08 ? 1.1 : 0.6,
    o: 0.08 + next() * 0.35,
  }));
}

const path = (points: readonly Point[]) => `M${points.map((p) => p.join(" ")).join("L")}Z`;
/** The star's radius: it grows with the tasks the task holds. */
const starSize = (held: number) => Math.min(7, 1.6 + Math.sqrt(held) * 1.3);
/** How far a star sits above, and its number below, the middle of its cell. */
const RISE = 9;
/** How far outside the circle a sector's name starts, past the outer rim. */
const NAME_GAP = 28;
/** The height of a capital: a lower name's letters point at the circle, so it is moved out by this. */
const CAP = "0.73em";

export interface Hover {
  id: string | null;
  up: ReadonlySet<string>;
  down: ReadonlySet<string>;
}

/** The star chart: the scope's outlines moved and scaled to the chart's circle, drawn as the approved mockup does; a drill is a new circle. Every task is its own cell
 * with its star and number; a task holding others is also the group of the cells it holds. Hover, click and right click are the caller's. */
export function ClustersChart({
  model,
  scope,
  frame,
  stage,
  roleOf,
  hover,
  on,
}: {
  model: ClustersModel;
  scope: Scope;
  frame: Frame;
  stage: Stage;
  roleOf: (state: string) => string | undefined;
  hover: Hover;
  on: {
    enter(cell: ClusterCell, e: React.PointerEvent): void;
    move(e: React.PointerEvent): void;
    leave(): void;
    click(cell: ClusterCell): void;
  };
}) {
  const board = scope.sector === null;
  const { at, cx, cy, r } = useMemo(() => circleOf(stage), [stage]);
  const stars = useMemo(() => sky(stage), [stage]);
  const ring = (radius: number, opacity: number) => (
    <circle cx={cx} cy={cy} r={radius} fill="none" strokeOpacity={opacity} />
  );
  const lit = (id: string) =>
    hover.id === null ? "" : id === hover.id ? " hot" : hover.up.has(id) ? " up" : hover.down.has(id) ? " dn" : "";
  const outline = (s: ClustersModel["sectors"][number]) => frame.sectors.get(s.id) ?? s.polygon;
  const label = (s: ClustersModel["sectors"][number]) => `${sectorName(s)} · ${s.count}`;
  const named = board ? model.sectors.flatMap((s, i) => (s.count >= 3 ? [{ s, i }] : [])) : [];
  const arc = r + NAME_GAP;
  const onRim = rimNames(
    named
      .filter(({ s }) => reachesRim(s.polygon))
      .map(({ s, i }) => {
        const [x, y] = at(middle(outline(s))),
          angle = Math.atan2(y - cy, x - cx);
        return { s, i, name: label(s), angle, lower: Math.sin(angle) > 0.25 };
      }),
    arc,
    stage.fs,
  );
  /** Whether a cell's number is drawn: it fits the cell's own outline, in pixels, at its place below the middle. */
  const numbered = (id: string, own: readonly Point[]) => {
    const [x, y] = middle(own);
    return numberFits(numberOf(id), [x, y + RISE], own, stage.fs);
  };
  const inner = named.flatMap(({ s, i }) => {
    if (reachesRim(s.polygon)) return [];
    const numbers = scope.drawn.flatMap(({ cell, sector }) => {
      const own = ownOf(frame.shapes.get(cell.id)!).map(at);
      if (sector !== s || !numbered(cell.id, own)) return [];
      const [x, y] = middle(own);
      return [numberBox(numberOf(cell.id), [x, y + RISE], stage.fs)];
    });
    const place = innerName(outline(s).map(at), numbers, label(s), stage.fs);
    return place ? [{ s, i, place }] : [];
  });
  return (
    <svg
      id="cl-svg"
      className={hover.id === null ? undefined : "hovering"}
      width={stage.w}
      height={stage.h}
      role="group"
      aria-label="Clusters chart"
    >
      <defs>
        <filter id="cl-glow" x="-200%" y="-200%" width="500%" height="500%">
          <feGaussianBlur stdDeviation="2.2" result="b" />
          <feMerge>
            <feMergeNode in="b" />
            <feMergeNode in="SourceGraphic" />
          </feMerge>
        </filter>
        {onRim.map(({ s, i, angle, span, lower }) => {
          const a0 = angle - span / 2,
            a1 = angle + span / 2;
          const p = (a: number) => `${cx + arc * Math.cos(a)} ${cy + arc * Math.sin(a)}`;
          return (
            <path
              key={s.id}
              id={`cl-arc-${i}`}
              d={lower ? `M${p(a1)}A${arc} ${arc} 0 0 0 ${p(a0)}` : `M${p(a0)}A${arc} ${arc} 0 0 1 ${p(a1)}`}
            />
          );
        })}
      </defs>
      <g className="sky" aria-hidden="true">
        {stars.map((s) => (
          <circle key={s.i} cx={s.x} cy={s.y} r={s.r} fillOpacity={s.o} />
        ))}
      </g>
      <g className="rim" aria-hidden="true">
        {ring(r + 4, 0.35)}
        {ring(r + 26, 0.18)}
        {Array.from({ length: 180 }, (_, i) => {
          const d = i * 2,
            a = (d * Math.PI) / 180,
            len = d % 30 === 0 ? 10 : d % 10 === 0 ? 6 : 3;
          return (
            <line
              key={d}
              x1={cx + (r + 4) * Math.cos(a)}
              y1={cy + (r + 4) * Math.sin(a)}
              x2={cx + (r + 4 + len) * Math.cos(a)}
              y2={cy + (r + 4 + len) * Math.sin(a)}
              strokeOpacity={d % 30 === 0 ? 0.5 : 0.25}
            />
          );
        })}
      </g>
      {scope.drawn.map((p) => {
        const { cell } = p,
          shape = frame.shapes.get(cell.id)!,
          own = ownOf(shape).map(at),
          [x, y] = middle(own);
        return (
          <g
            key={cell.id}
            className={`star${lit(cell.id)}`}
            data-id={cell.id}
            aria-label={`${cell.id} ${cell.title}`}
            style={tint(p)}
            onPointerEnter={(e) => on.enter(cell, e)}
            onPointerMove={on.move}
            onPointerLeave={on.leave}
            onClick={() => on.click(cell)}
          >
            <path className="cell" d={path(own)} />
            <circle
              className="dot"
              data-role={roleOf(cell.state)}
              cx={x}
              cy={y - RISE}
              r={starSize(cell.held)}
              filter="url(#cl-glow)"
            />
            {numbered(cell.id, own) && (
              <text className="cell-n" x={x} y={y + RISE} textAnchor="middle">
                {numberOf(cell.id)}
              </text>
            )}
          </g>
        );
      })}
      <g className="groups" aria-hidden="true">
        {board &&
          model.sectors.map((s, i) => (
            <path key={s.id} className="sector" d={path(outline(s).map(at))} style={tint({ sector: s, hue: i })} />
          ))}
        {scope.groups.map((p) => (
          <path key={p.cell.id} d={path(frame.shapes.get(p.cell.id)!.polygon.map(at))} style={tint(p)} />
        ))}
      </g>
      {onRim.map(({ s, i, lower }) => (
        <text key={s.id} className="sec-l" dy={lower ? CAP : 0} style={tint({ sector: s, hue: i })} aria-hidden="true">
          <textPath href={`#cl-arc-${i}`} startOffset="50%" textAnchor="middle">
            {label(s)}
          </textPath>
        </text>
      ))}
      {inner.map(({ s, i, place: { x, y, turn, size } }) => (
        <text
          key={s.id}
          className="sec-l"
          transform={`translate(${x} ${y}) rotate(${turn})`}
          textAnchor="middle"
          style={{ ...tint({ sector: s, hue: i }), fontSize: size }}
          aria-hidden="true"
        >
          {label(s)}
        </text>
      ))}
    </svg>
  );
}
