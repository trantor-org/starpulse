// The Admin view's Board card: what the server keeps for every device and the writes that change it. The hours are the server's to validate.
import { apiFetch } from "../../api/apiFetch";
import {
  KEEPS_DEFAULT,
  loadKeeps,
  type BoardKeeps,
  type Keep,
  type KeepMode,
  type KeepView,
} from "../../shared/boardKeep";
import { writeSettings, type Saved, type Settings } from "./adminSettings";

export interface KeepState {
  /** What the server holds, and what each view draws by. */
  keeps: BoardKeeps;
  /** Each hours field's text. */
  drafts: Record<KeepView, string>;
  /** How the last change ended. */
  outcome: Saved;
}

const draftsOf = (k: BoardKeeps): Record<KeepView, string> => ({
  starmap: String(k.starmap.hours),
  kanban: String(k.kanban.hours),
});

export class BoardKeepStore {
  private view: KeepState = { keeps: KEEPS_DEFAULT, drafts: draftsOf(KEEPS_DEFAULT), outcome: { kind: "idle" } };
  private listeners = new Set<() => void>();
  private sent: Record<KeepView, number> = { starmap: 0, kanban: 0 };
  constructor(private fetcher: typeof apiFetch = apiFetch) {}

  get = () => this.view;
  keeps = () => this.view.keeps;
  subscribe = (fn: () => void) => {
    this.listeners.add(fn);
    return () => this.listeners.delete(fn);
  };
  private set(patch: Partial<KeepState>) {
    this.view = { ...this.view, ...patch };
    for (const fn of this.listeners) fn();
  }

  /** Bring in the server's choices once they arrive. */
  adopt(settings: Settings) {
    const keeps = loadKeeps(settings.board, settings.timezone);
    this.set({ keeps, drafts: draftsOf(keeps) });
  }

  /** The input's new text; the last message no longer describes it. */
  edit(view: KeepView, text: string) {
    this.set({ drafts: { ...this.view.drafts, [view]: text }, outcome: { kind: "idle" } });
  }

  /** Keep `mode` for `view`, with the hours the server holds. */
  pick(view: KeepView, mode: KeepMode): Promise<void> {
    return this.send(view, { keep: mode });
  }

  /** Keep the hours field's text for `view`. A number is sent as one and anything else as typed, so the server's refusal names it. */
  commit(view: KeepView): Promise<void> {
    const text = this.view.drafts[view].trim();
    if (text === String(this.view.keeps[view].hours)) return Promise.resolve();
    return this.send(
      view,
      { keep: "hours", hours: text !== "" && Number.isFinite(Number(text)) ? Number(text) : text },
      text,
    );
  }

  /** `typed` is the hours text sent: a refusal of the field then reads as the range it must be in, with the value it got. */
  private async send(view: KeepView, patch: Record<string, unknown>, typed?: string) {
    const turn = ++this.sent[view];
    const draft = this.view.drafts[view];
    const outcome = await writeSettings(this.fetcher, { board: { [view]: patch } });
    if (turn !== this.sent[view]) return; // a later write of this view answers for it
    if (outcome.kind === "refused" && typed !== undefined && outcome.reason.includes(`board.${view}.hours`)) {
      return this.set({
        outcome: {
          kind: "refused",
          reason: `board.${view}.hours must be a number of hours from 1 to 720; got "${typed}".`,
        },
      });
    }
    if (outcome.kind !== "saved") return this.set({ outcome });
    const next = { ...this.view.keeps[view], ...patch } as Keep;
    const keeps = { ...this.view.keeps, [view]: next };
    const drafts =
      this.view.drafts[view] === draft ? { ...this.view.drafts, [view]: String(next.hours) } : this.view.drafts; // text typed since stays
    this.set({ keeps, drafts, outcome });
  }
}
