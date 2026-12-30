// The Kanban template's host: `useKanbanBoard` answers everything the board draws from the held cards and the operator's Interaction state,
// and the rest is what the template draws with. A built-in template imports its own folder and this module, never another.
export { lower, upper } from "../shared/upper";
import { useCallback, useMemo } from "react";
import type { HudState } from "../render/hud";
import { withoutArchived } from "../features/kanban/archive";
import { applyTaskRecord, unheld, type KanbanTask, type Layout, type Prefs } from "../features/kanban/kanbanModel";
import { place, type MoveState } from "../features/kanban/move";
import { placeClaims, type StartState } from "../features/kanban/start";
import type { TaskRecord } from "../features/kanban/taskViewModel";
import { NO_DERIVED, chainRole, columnsOf, layout, matchingLabels, stackOf, unheldShown } from "./derive";

export type { HudState } from "../render/hud";
export type { Pull, Roles, TaskSpend } from "../api";
export { pageBuild } from "../api/pageBuild";
export { taskWrites } from "../api/taskWrites";
export { ArchiveDialog } from "../features/kanban/ArchiveConfirm";
export { archiveDialogKey } from "../features/kanban/archive";
export { postFreeze } from "../features/kanban/freeze";
export { FreezeDialog } from "../features/kanban/FreezeConfirm";
export {
  CLOSED,
  actorFault,
  applySuggestion,
  ciTone,
  clearFilters,
  filtersActive,
  hideMilestone,
  hideTask,
  offBoardTask,
  sessionChip,
  show,
  showAll,
  stackStep,
  toggleFold,
  unstacked,
  withRecordPulls,
  laneTotal,
  type KanbanTask,
  type PhaseAt,
  type Prefs,
  type Stack,
  type StackEvent,
  type StackOpen,
} from "../features/kanban/kanbanModel";
export { linkedTask, loadPrefs, savePrefs, withoutFilters } from "../features/kanban/kanbanPrefs";
export { timeToPaint } from "../shared/timings";
export { MilestoneOutline } from "../features/kanban/MilestoneOutline";
export {
  codeParts,
  judgedBy,
  standingOf,
  targets,
  warnsOf,
  type MoveStore,
  type Refusal,
  type Target,
} from "../features/kanban/move";
export { NewTaskAction } from "../features/kanban/NewTask";
export { sessionNickname } from "../features/kanban/nickname";
export { KANBAN_READS } from "../api/kanbanReads";
export {
  canDrag,
  dropAsks,
  modelsOf,
  runsOn,
  startLane,
  startable,
  type Asking,
  type Claiming,
  type Failed,
  type Harnesses,
  type Pick,
  type StartStore,
} from "../features/kanban/start";
export { TaskDialog, useTaskDialog } from "../features/kanban/taskDialog";
export { UnreadNote } from "../shared/UnreadNote";
export {
  READ_AHEAD_MS,
  DetailCache,
  fetchDetail,
  fetchRecord,
  fetchSpend,
  fetchWhole,
  mergeRows,
  recordOf,
  type TaskDetail,
  type TaskRecord,
  type TaskWhole,
} from "../features/kanban/taskViewModel";
export { WarnConfirm } from "../features/kanban/WarnConfirm";
export { AccountButtons, downAccounts, downWords, taskCount, useAccountOffers } from "../shared/accountSwitch";
export { ChoiceMenu } from "../shared/ChoiceMenu";
export { ago, type ClockMode } from "../shared/clock";
export { frozenNote } from "../shared/frozen";
export { useViewActive } from "../shared/Kept";
export { useMarkDrawn } from "../shared/boardDrawn";
export { browserStorage, PHONE } from "../shared/nav";
export { usePhone } from "../shared/usePhone";
export { useScrollRest } from "../shared/scrollRest";
export { SearchClear } from "../shared/SearchClear";
export { Viewport, ViewportRow } from "../shared/ViewportRows";

const NO_BOARD: Layout = { columns: [], cross: new Map(), shown: 0, total: 0, hidden: 0 };

export interface BoardAsked {
  hud: HudState;
  moved: MoveState;
  started: StartState;
  /** The full records saved since the snapshot `source` they were saved over, whose fields their cards take until the next one. */
  edited: Record<string, { record: TaskRecord; source: KanbanTask[] }>;
  /** The cards archived since, gone before the stream agrees. */
  gone: ReadonlySet<string>;
  prefs: Prefs;
  unheldOnly: boolean;
  /** The card under the pointer. */
  hovered: string | null;
  /** A card is being dragged, so no chain is drawn. */
  dragging: boolean;
  /** False while a direct link's modal draws ahead of the board: nothing only the board draws is computed. */
  drawBoard: boolean;
}

export function useKanbanBoard({
  hud,
  moved,
  started,
  edited,
  gone,
  prefs,
  unheldOnly,
  hovered,
  dragging,
  drawBoard,
}: BoardAsked) {
  const { roles } = hud;
  const cards = useMemo(
    () =>
      withoutArchived(
        placeClaims(place(hud.cards, moved), started, roles).map((card) => {
          const saved = edited[card.id];
          return saved?.source === hud.cards ? applyTaskRecord(card, saved.record) : card;
        }),
        gone,
      ),
    [edited, gone, hud.cards, moved, started, roles],
  );
  const unheldCount = unheldShown(cards, roles, prefs).length;
  const only = unheldOnly && unheldCount > 0;
  const lane = useMemo(
    () => (only ? cards.filter((t) => t.lane !== roles.working || unheld(t, roles)) : cards),
    [cards, roles, only],
  );
  // the derived values of the cards as the server last sent them, so an optimistic move leaves them; the board-only narrowing waits for the board's own render: a direct link's modal draws without it
  const derived = hud.derived ?? NO_DERIVED;
  const view = useMemo(
    () => (drawBoard ? layout(lane, hud.names, roles, prefs, derived) : NO_BOARD),
    [drawBoard, lane, hud.names, roles, prefs, derived],
  );
  const holds = useMemo(() => new Map(Object.entries(derived.holds)), [derived]);
  const blockers = useMemo(() => {
    const open = new Map(cards.map((t) => [t.id, t]));
    return derived.holders.flatMap(({ id, holds: n }) => (open.has(id) ? [{ task: open.get(id)!, holds: n }] : []));
  }, [cards, derived]);
  const chain = useMemo(
    () => (hovered && !dragging ? chainRole(cards, hovered, roles) : null),
    [cards, hovered, dragging, roles],
  );
  const lanes = useMemo(() => columnsOf(roles), [roles]);
  const suggestions = useMemo(() => matchingLabels(derived.options.labels, prefs.query), [derived, prefs.query]);
  const { assignees, milestones } = derived.options;
  const { outline } = derived;
  /** The stack the drawn card `id` sits in, when it has company. */
  const stackWith = useCallback((id: string) => stackOf(view, id), [view]);
  return {
    cards,
    unheldCount,
    view,
    holds,
    blockers,
    chain,
    lanes,
    suggestions,
    assignees,
    milestones,
    outline,
    stackWith,
  };
}
