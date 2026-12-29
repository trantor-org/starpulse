// The Kanban view's moves: what a drag offers, the card that lands at once while the board writer is asked, and the refusal that
// returns it. The writer decides; the snapshot's verdicts only forecast it, so a late refusal still has to put the card back.
import { apiFetch, PAGE_ACTOR } from "../../api/apiFetch";
import { refusalOf } from "../../api/refusal";
import type { Move, RuleBreak } from "../../api";
import type { AllowedTransitionV1, AllowedTransitionsV1 } from "../../api/types.gen";
import type { KanbanTask } from "./kanbanModel";
import { DETAIL_TIMEOUT_MS, fetchTransitions, transitionsUrl } from "./taskViewModel";
import { upper } from "../../shared/upper";

/** How long a taken move may wait for the task actor to make it before the card returns. */
export const TAKEN_WAIT_MS = 30_000;

/** The writer's answer to a move: done, or refused with its reason and the skill that satisfies it (empty when none). */
export type Reply = { ok: true } | { ok: false; reason: string; skill: string };
export type Post = (task: string, to: string, from: string) => Promise<Reply>;

/** A move the card shows as made, since `at` (epoch seconds): `saving` until the writer confirms, then held until the stream reports the lane. */
export interface Pending {
  from: string;
  to: string;
  saving: boolean;
  at: number;
}
export interface Refusal {
  from: string;
  to: string;
  reason: string;
  skill: string;
}
/** An operator move that breaks lane rules, waiting on Confirm: `busy` while the write runs, `refused` the writer's reason once it turned it down. */
export interface Overriding {
  task: KanbanTask;
  to: string;
  warnings: RuleBreak[];
  busy: boolean;
  refused: string | null;
}
export interface MoveState {
  pending: Record<string, Pending>;
  refused: Record<string, Refusal>;
  asking: Overriding | null;
}

/** What dropping on a column does: the card's own column, an allowed move, one a declared guard refuses, or none the machine offers. */
export type Target = { kind: "here" | "ok" | "no" } | { kind: "guard"; reason: string; skill: string };

/** The verdict as the page's operator meets it: the snapshot's own, or the one kept for the operator when a guard treats it apart, or a refusal naming who writes the move when the board machine declares writers and the operator is none of them. */
export const asOperator = (move: Move): Move => {
  const own = move.actors?.[PAGE_ACTOR];
  const verdict = own ? { ...move, ...own } : move;
  const writers = verdict.writers ?? [];
  if (!writers.length || writers.includes(PAGE_ACTOR)) return verdict;
  return {
    ...verdict,
    allowed: false,
    reason: `only the ${writers.join(" or ")} may make this move, not the ${PAGE_ACTOR}`,
  };
};

/** The rules `to` would break if the page's operator moved `task` there, which the operator may still confirm; empty when the move breaks none or is refused. */
export const warnsOf = (task: KanbanTask, to: string): RuleBreak[] => {
  const verdict = task.moves[to] && asOperator(task.moves[to]);
  return verdict?.allowed ? (verdict.warnings ?? []) : [];
};

export const targets = (task: KanbanTask, columns: string[]): Record<string, Target> =>
  Object.fromEntries(
    columns.map((column): [string, Target] => {
      const verdict = task.moves[column] && asOperator(task.moves[column]);
      if (column === task.lane) return [column, { kind: "here" }];
      if (!verdict) return [column, { kind: "no" }];
      return [
        column,
        verdict.allowed ? { kind: "ok" } : { kind: "guard", reason: verdict.reason ?? "", skill: verdict.skill ?? "" },
      ];
    }),
  );

const without = <T>(map: Record<string, T>, id: string) =>
  Object.fromEntries(Object.entries(map).filter(([key]) => key !== id));

/** The moves the board's guards judge for one task now, or null when they could not be read. */
export type Standing = (id: string) => Promise<KanbanTask["moves"] | null>;

export class MoveStore {
  private state: MoveState = { pending: {}, refused: {}, asking: null };
  private listeners = new Set<() => void>();
  constructor(
    private post: Post,
    private clock: () => number = () => Date.now() / 1000,
    private standing?: Standing,
  ) {}

  get = () => this.state;
  /** The moves the board's guards judge for `id` now, null when the store has no such read or it failed. */
  guarded = (id: string): Promise<KanbanTask["moves"] | null> =>
    this.standing ? this.standing(id).catch(() => null) : Promise.resolve(null);
  subscribe = (fn: () => void) => {
    this.listeners.add(fn);
    return () => this.listeners.delete(fn);
  };
  private set(patch: Partial<MoveState>) {
    this.state = { ...this.state, ...patch };
    for (const fn of this.listeners) fn();
  }

  /** Drop `task` on column `to`: a refusal on the card with no request when the verdict says so, a question when the move breaks rules the operator may override, else the card lands at once and the writer is asked. */
  async drop(streamed: KanbanTask, to: string): Promise<void> {
    const { id, lane: from } = streamed;
    if (to === from || this.state.pending[id] || this.state.asking) return;
    let task = streamed;
    if (this.standing) {
      task = await this.judged(streamed);
      if (this.state.pending[id] || this.state.asking) return; // another drop landed or asked while the guards were read
    }
    const verdict = task.moves[to] && asOperator(task.moves[to]);
    if (!verdict || !verdict.allowed) {
      const refusal = {
        from,
        to,
        reason: verdict?.reason ?? noMove(from, to),
        skill: verdict?.skill ?? "",
      };
      this.set({ refused: { ...this.state.refused, [id]: refusal } });
      return;
    }
    const warnings = warnsOf(task, to);
    if (warnings.length) {
      this.set({
        refused: without(this.state.refused, id),
        asking: { task, to, warnings: [...warnings], busy: false, refused: null },
      });
      return;
    }
    await this.land(task, to, false);
  }

  /** The card with the moves the board's guards judge now: the streamed ones leave the guards unjudged, and a failed read leaves the card as it was. */
  private async judged(task: KanbanTask): Promise<KanbanTask> {
    const fresh = await this.guarded(task.id);
    return fresh ? judgedBy(task, fresh) : task;
  }

  /** The operator's Confirm: the move the question held is written as an ordinary move. */
  async confirm(): Promise<void> {
    const asking = this.state.asking;
    if (!asking || asking.busy || asking.refused) return;
    this.set({ asking: { ...asking, busy: true } });
    await this.land(asking.task, asking.to, true);
  }

  /** The operator's Cancel: nothing is written, and none while the write runs. */
  cancel() {
    if (this.state.asking && !this.state.asking.busy) this.set({ asking: null });
  }

  /** The card lands in `to` at once, `saving` until the writer answers; a refusal returns it, onto the question when `asked`, else onto the card. */
  private async land(task: KanbanTask, to: string, asked: boolean): Promise<void> {
    const { id, lane: from } = task;
    const entry: Pending = { from, to, saving: true, at: this.clock() };
    this.set({ refused: without(this.state.refused, id), pending: { ...this.state.pending, [id]: entry } });
    const reply = await this.post(id, to, from);
    const closed = asked ? null : this.state.asking; // only the confirmed move closes the question; another card's warning stays
    if (!this.state.pending[id]) return this.set({ asking: closed }); // the stream already moved the card
    if (reply.ok) {
      this.set({ asking: closed, pending: { ...this.state.pending, [id]: { ...entry, saving: false } } });
      setTimeout(() => this.lapse(id, entry), TAKEN_WAIT_MS);
    } else if (asked)
      this.set({
        pending: without(this.state.pending, id),
        asking: { ...this.state.asking!, busy: false, refused: reply.reason },
      });
    else
      this.set({
        pending: without(this.state.pending, id),
        refused: { ...this.state.refused, [id]: { from, to, reason: reply.reason, skill: reply.skill } },
      });
  }

  /** The task actor makes a taken move from its request; one it has not made in `TAKEN_WAIT_MS` returns the card with that as the reason. */
  private lapse(id: string, entry: Pending) {
    if (this.state.pending[id]?.at !== entry.at) return;
    const reason = "the task actor has not made the move yet; it may have refused it";
    this.set({
      pending: without(this.state.pending, id),
      refused: { ...this.state.refused, [id]: { from: entry.from, to: entry.to, reason, skill: "" } },
    });
  }

  dismiss(id: string) {
    this.set({ refused: without(this.state.refused, id) });
  }

  /** The streamed board: a pending move or refusal ends once the card is no longer in the lane it was dropped from. */
  sync(cards: KanbanTask[]) {
    const lane = new Map(cards.map((c) => [c.id, c.lane]));
    const asking = this.state.asking;
    if (asking && !asking.busy && lane.has(asking.task.id) && lane.get(asking.task.id) !== asking.task.lane)
      this.set({ asking: null });
    const stale = (entry: { from: string }, id: string) => lane.has(id) && lane.get(id) !== entry.from;
    const pending = Object.fromEntries(Object.entries(this.state.pending).filter(([id, p]) => !stale(p, id)));
    const refused = Object.fromEntries(Object.entries(this.state.refused).filter(([id, r]) => !stale(r, id)));
    if (
      Object.keys(pending).length !== Object.keys(this.state.pending).length ||
      Object.keys(refused).length !== Object.keys(this.state.refused).length
    ) {
      this.set({ pending, refused });
    }
  }
}

/** The cards with each pending move already made: in the target column, newest there, so it lands at the top. */
export const place = (tasks: KanbanTask[], state: MoveState): KanbanTask[] =>
  tasks.map((t) => {
    const p = state.pending[t.id];
    return p ? { ...t, lane: p.to, entered: p.at, live: { machine: "board", state: p.to, at: p.at } } : t;
  });

/** The verdict the operator meets on each column: several events can lead to one, so an event the operator may send there speaks for it, else one only a rule refuses, else another actor's. */
const byColumn = (transitions: AllowedTransitionV1[]): Record<string, AllowedTransitionV1> => {
  const rank = (move: AllowedTransitionV1) => (move.allowed ? 2 : move.sendable ? 1 : 0);
  const best: Record<string, AllowedTransitionV1> = {};
  for (const move of transitions) if (!best[move.to] || rank(move) > rank(best[move.to])) best[move.to] = move;
  return best;
};

const noMove = (from: string, to: string) => `the board machine has no move from ${from} to ${to}`;

/**
 * Read where the task is and the events it may be sent, then send the one that leads to `to`: a card whose task has left
 * the lane it was dragged `from` is refused here. The server records the operator's move as a request and the task actor
 * makes it, so an answer of ok is a request taken, not the lane written.
 */
export async function postMove(
  task: string,
  to: string,
  from: string,
  fetcher: typeof apiFetch = apiFetch,
): Promise<Reply> {
  const key = encodeURIComponent(task);
  const changed = { ok: false, reason: `${task} changed since it was opened`, skill: "" } as const;
  let response: Response;
  try {
    const signal = AbortSignal.timeout(DETAIL_TIMEOUT_MS); // the reads alone: a write given up may still have landed
    const [held, listed] = await Promise.all([
      fetcher(`/api/v1/tasks/${key}?view=BASIC`, { signal }),
      fetcher(transitionsUrl(task), { signal }),
    ]);
    response = held.ok ? listed : held;
    if (response.ok) {
      const { state } = (await held.json()) as { state: string };
      if (upper(state) !== upper(from)) return changed;
      const { transitions } = (await listed.json()) as AllowedTransitionsV1;
      const move = Object.values(byColumn(transitions)).find((each) => upper(each.to) === upper(to));
      if (!move) return { ok: false, reason: noMove(from, to), skill: "" };
      response = await fetcher("/api/v1/machines/board:transition", {
        method: "POST",
        body: JSON.stringify({ key: task, event: move.event, to: move.to }),
      });
    }
  } catch {
    return { ok: false, reason: "the move did not reach the server", skill: "" };
  }
  if (response.ok) return { ok: true };
  const { message, reason, skill } = await refusalOf(response);
  // the server's wording of either names the etag or the event, which the page never shows
  if (reason === "STALE_EDIT" || reason === "NO_SUCH_TRANSITION") return { ...changed, skill };
  return { ok: false, reason: message ?? `the server answered ${response.status}`, skill };
}

/** `task` with the guarded `moves` read over its streamed, unjudged ones. */
export const judgedBy = (task: KanbanTask, moves: KanbanTask["moves"]): KanbanTask => ({
  ...task,
  moves: { ...task.moves, ...moves },
});

/** The verdict on one column as the task's record lists it: each actor's verdict beside the column's own. */
export type Judged = Omit<Move, "actors"> & {
  to: string;
  actors: ({ actor: string } & NonNullable<Move["actors"]>[string])[];
};

/** Guarded verdicts by column, as the streamed snapshot's unjudged moves are keyed. */
export const standingOf = (moves: Judged[]): KanbanTask["moves"] =>
  Object.fromEntries(
    moves.map(({ to, actors, ...move }) => [
      to,
      { ...move, actors: Object.fromEntries(actors.map(({ actor, ...verdict }) => [actor, verdict])) },
    ]),
  );

/** The actors who may send one of the events that lead to `to`; none when anyone may send one of them. */
const writersTo = (transitions: AllowedTransitionV1[], to: string): string[] => {
  const named = transitions.filter((move) => move.to === to).map((move) => move.writers);
  return named.every((writers) => writers.length) ? [...new Set(named.flat())] : [];
};

/** The guarded verdict on each column for `task`, from the moves its machine lists; the streamed snapshot leaves them unjudged. */
export async function fetchStanding(
  task: string,
  fetcher: typeof apiFetch = apiFetch,
): Promise<KanbanTask["moves"] | null> {
  const found = await fetchTransitions(task, fetcher);
  return (
    found &&
    Object.fromEntries(
      Object.entries(byColumn(found)).map(([to, { allowed, reason, skill, warnings }]) => [
        to,
        { allowed, reason, skill, warnings, writers: writersTo(found, to) },
      ]),
    )
  );
}

/** `text` split at its `backtick` pairs: the guard's wording quotes the criterion it needs. */
export const codeParts = (text: string): { code: boolean; text: string }[] =>
  text
    .split(/`([^`]*)`/)
    .map((part, i) => ({ code: i % 2 === 1, text: part }))
    .filter((p) => p.text);
