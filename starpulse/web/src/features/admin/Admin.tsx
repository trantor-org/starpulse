// The Admin view: the settings every device shares, in a main-area view like the Kanban. Font size, Motion, Opens on, Kanban cards and Clock; the
// Preview card draws a small Star Map and a Kanban card at the chosen scale, density and motion, with the Theme card under it, so the choice
// is judged before leaving the view.
import { useSyncExternalStore, type ReactNode } from "react";
import { SCALE, type AdminStore } from "./adminPrefs";
import { Outcome } from "./Outcome";
import { clockHm, type ClockMode } from "../../shared/clock";
import type { KeepMode, KeepView } from "../../shared/boardKeep";
import type { BoardKeepStore } from "./boardKeep";
import { Preview } from "./theme/Preview";
import { upper } from "../../shared/upper";

/** A row of exclusive choices, one pressed. */
function Seg<T extends string>({
  label,
  value,
  options,
  onPick,
}: {
  label: string;
  value: T;
  options: readonly (readonly [T, string])[];
  onPick: (v: T) => void;
}) {
  return (
    <div className="seg" role="group" aria-label={label}>
      {options.map(([v, name]) => (
        <button key={v} type="button" aria-pressed={v === value} onClick={() => onPick(v)}>
          {name}
        </button>
      ))}
    </div>
  );
}

/** The time of the example beside the Clock choice, written as the choice writes every time on the page. */
const sample = (clock: "24" | "12") => clockHm(Date.now() / 1000, clock);

const KEEPS: readonly (readonly [KeepMode, string])[] = [
  ["midnight", "Until midnight"],
  ["hours", "For"],
  ["off", "Not kept"],
];
const KEEP_ROWS: readonly (readonly [KeepView, string, string, string])[] = [
  ["starmap", "Star Map", "How long a Done task stays drawn by the sun", "Star Map keeps a Done task"],
  ["kanban", "Kanban", "How long a Done card stays in the Done column", "Kanban keeps a Done card"],
];

/** The Board card: how long each view keeps a Done card, which the server keeps and validates for every device. */
function BoardCard({ store }: { store: BoardKeepStore }) {
  const { keeps, drafts, outcome } = useSyncExternalStore(store.subscribe, store.get);
  return (
    <section className="card" id="board">
      <h2>
        Board <span className="c">how long a Done card stays · shared by every device</span>
      </h2>
      {KEEP_ROWS.map(([view, name, hint, label]) => (
        <div className="row keep" key={view}>
          <div>
            <div className="lb">{name}</div>
            <div className="hint">{hint}</div>
          </div>
          <div>
            <div className="hours keep">
              <Seg
                label={label}
                value={keeps[view].keep}
                options={KEEPS}
                onPick={(mode) => void store.pick(view, mode)}
              />
              <span className="for">
                <input
                  inputMode="decimal"
                  value={drafts[view]}
                  aria-label={`${label} for, in hours`}
                  disabled={upper(keeps[view].keep) !== "HOURS"}
                  onChange={(e) => store.edit(view, e.target.value)}
                  onBlur={() => void store.commit(view)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter") void store.commit(view);
                    if (e.key === "Escape") store.edit(view, String(keeps[view].hours));
                  }}
                />{" "}
                h
              </span>
            </div>
            <div className="hint">
              {upper(keeps[view].keep) === "MIDNIGHT" ? `Midnight in ${keeps.timezone}` : "1 to 720 hours"}
            </div>
          </div>
        </div>
      ))}
      <Outcome saved={outcome} />
      <div className="foot">{outcome.kind === "idle" && "Changes save for every device as you make them."}</div>
    </section>
  );
}

/**
 * `scheduler` and `theme` draw the Scheduler and Theme cards: each card is its own
 * feature, so App hands them in, `scheduler` with the clock it is to show. The left column holds the settings, the right the Preview
 * and the Theme card under it at the same width.
 */
export function Admin({
  store,
  board,
  scheduler,
  theme,
}: {
  store: AdminStore;
  board: BoardKeepStore;
  scheduler: (clock: ClockMode) => ReactNode;
  theme?: ReactNode;
}) {
  const { scale, motion, opensOn, density, clock } = useSyncExternalStore(store.subscribe, store.get);
  const saved = useSyncExternalStore(store.subscribe, store.saved);
  return (
    <div id="admin">
      <header>
        <span className="title">Admin</span>
        <span className="count">settings shared by every device, and the StarPulse server</span>
      </header>
      <div className="grid">
        <div className="col">
          <section className="card">
            <h2>
              Display <span className="c">shared by every device</span>
            </h2>
            <div className="row">
              <div>
                <div className="lb">Font size</div>
                <div className="hint">Panels, Kanban cards and Star Map labels</div>
              </div>
              <div>
                <div className="scale">
                  <input
                    type="range"
                    min={SCALE.min}
                    max={SCALE.max}
                    step={SCALE.step}
                    value={scale}
                    aria-label="Font size"
                    aria-valuetext={`${scale}%`}
                    onChange={(e) => store.setScale(Number(e.target.value))}
                  />
                  <span className="pct">{scale}%</span>
                </div>
                <div className="ticks">
                  {SCALE.ticks.map((v) => (
                    <button key={v} type="button" onClick={() => store.setScale(v)}>
                      {v}%
                    </button>
                  ))}
                </div>
              </div>
            </div>
            <div className="row">
              <div>
                <div className="lb">Motion</div>
                <div className="hint">Pulses travel, cards animate and the Star Map redraws as it moves</div>
              </div>
              <div>
                <button
                  type="button"
                  className="sw"
                  role="switch"
                  aria-checked={motion}
                  aria-label="Motion"
                  onClick={() => store.setMotion(!motion)}
                />
              </div>
            </div>
            <div className="row">
              <div>
                <div className="lb">Opens on</div>
                <div className="hint">When the address names no view</div>
              </div>
              <Seg
                label="Opens on"
                value={opensOn}
                options={[
                  ["star-map", "Star Map"],
                  ["kanban", "Kanban"],
                ]}
                onPick={(v) => store.setOpensOn(v)}
              />
            </div>
            <div className="row">
              <div>
                <div className="lb">Kanban cards</div>
                <div className="hint">Compact shows one title line, no labels</div>
              </div>
              <Seg
                label="Kanban cards"
                value={density}
                options={[
                  ["comfortable", "Comfortable"],
                  ["compact", "Compact"],
                ]}
                onPick={(v) => store.setDensity(v)}
              />
            </div>
            <div className="row">
              <div>
                <div className="lb">Clock</div>
                <div className="hint">Navigator time, panels and tooltips, now {sample(clock)} MST</div>
              </div>
              <Seg
                label="Clock"
                value={clock}
                options={[
                  ["24", "24-hour"],
                  ["12", "12-hour"],
                ]}
                onPick={(v) => store.setClock(v)}
              />
            </div>
            <Outcome saved={saved} />
            <div className="foot">
              {saved.kind === "idle" && "Changes save for every device as you make them."}
              <button type="button" className="btn" onClick={() => store.reset()}>
                Reset to defaults
              </button>
            </div>
          </section>
          <BoardCard store={board} />
          {scheduler(clock)}
        </div>
        <div className="col">
          <Preview scale={scale} compact={upper(density) === "COMPACT"} motion={motion} />
          {theme}
        </div>
      </div>
    </div>
  );
}
