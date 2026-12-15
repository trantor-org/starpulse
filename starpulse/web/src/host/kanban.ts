// The Kanban template's host: `useKanbanBoard` answers everything the board draws from the held cards and the operator's Interaction state,
// and the rest is what the template draws with. A built-in template imports its own folder and this module, never another.
import { useCallback, useMemo } from "react";
import type { HudState } from "../render/hud";
import { withoutArchived } from "../features/kanban/archive";
import { applyTaskRecord, unheld, type KanbanTask, type Layout, type Prefs } from "../features/kanban/kanbanModel";
import { place, type MoveState } from "../features/kanban/move";
import { placeClaims, type StartState } from "../features/kanban/start";
import type { TaskRecord } from "../features/kanban/taskViewModel";
import { assigneeOptions, chainRole, columnsOf, holdCounts, holders, labelSuggestions, layout, milestoneOptions, milestoneOutline, stackOf, unheldShown, whyHidden } from "./derive";

export type { HudState } from "../render/hud";
export type { Pull, Roles } from "../api";
export { pageBuild } from "../api/pageBuild";
export { ArchiveDialog } from "../features/kanban/ArchiveConfirm";
export { archiveDialogKey } from "../features/kanban/archive";
export { postFreeze } from "../features/kanban/freeze";
export {
  CLOSED, actorFault, applySuggestion, ciTone, clearFilters, filtersActive, hideMilestone, hideTask, offBoardTask, sessionChip, show, showAll,
  stackStep, toggleFold, unstacked, withRecordPulls, workedTotal,
  type KanbanTask, type PhaseAt, type Prefs, type Stack, type StackEvent, type StackOpen,
} from "../features/kanban/kanbanModel";
export { linkedTask, loadPrefs, savePrefs, withoutFilters } from "../features/kanban/kanbanPrefs";
export { MilestoneOutline } from "../features/kanban/MilestoneOutline";
export { codeParts, judgedBy, standingOf, targets, warnsOf, type MoveStore, type Refusal, type Target } from "../features/kanban/move";
export { NewTaskAction } from "../features/kanban/NewTask";
export { sessionNickname } from "../features/kanban/nickname";
export { canDrag, dropAsks, modelsOf, runsOn, startLane, startable, type Asking, type Claiming, type Failed, type Harnesses, type Pick, type StartStore } from "../features/kanban/start";
export { TaskView } from "../features/kanban/TaskView";
export { PRE_DRAW_REST_MS, READ_AHEAD_MS, DetailCache, fetchDetail, fetchRecord, machineRows, mergeRows, type TaskDetail, type TaskRecord } from "../features/kanban/taskViewModel";
export { WarnConfirm } from "../features/kanban/WarnConfirm";
export { ChoiceMenu } from "../shared/ChoiceMenu";
export { ago } from "../shared/clock";
export { frozenNote } from "../shared/frozen";
export { useViewActive } from "../shared/Kept";
export { browserStorage, PHONE } from "../shared/nav";
export { useScrollRest } from "../shared/scrollRest";
export { SearchClear } from "../shared/SearchClear";
export { Viewport, ViewportRow } from "../shared/ViewportRows";

const NO_BOARD: Layout = { columns: [], cross: new Map(), shown: 0, total: 0, hidden: 0 };
const NO_HOLDS: ReturnType<typeof holdCounts> = new Map();
const NO_CARDS: KanbanTask[] = [];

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
  /** The card under the pointer, or the one the Recent rail points at. */
  hovered: string | null;
  /** A card is being dragged, so no chain is drawn. */
  dragging: boolean;
  spot: string | null;
  /** False while a direct link's modal draws ahead of the board: nothing only the board draws is computed. */
  drawBoard: boolean;
}

export function useKanbanBoard({ hud, moved, started, edited, gone, prefs, unheldOnly, hovered, dragging, spot, drawBoard }: BoardAsked) {
  const { roles } = hud;
  const cards = useMemo(() => withoutArchived(placeClaims(place(hud.cards, moved), started, roles).map((card) => {
    const saved = edited[card.id];
    return saved?.source === hud.cards ? applyTaskRecord(card, saved.record) : card;
  }), gone), [edited, gone, hud.cards, moved, started, roles]);
  const unheldCount = unheldShown(cards, roles, prefs).length;
  const only = unheldOnly && unheldCount > 0;
  const lane = useMemo(() => (only ? cards.filter((t) => t.lane !== roles.working || unheld(t, roles)) : cards), [cards, roles, only]);
  // the board-only derivations wait for the board's own render: a direct link's modal draws without them
  const view = useMemo(() => (drawBoard ? layout(lane, hud.names, roles, prefs, hud.columns) : NO_BOARD), [drawBoard, lane, hud.names, roles, prefs, hud.columns]);
  const holds = useMemo(() => (drawBoard ? holdCounts(cards, roles) : NO_HOLDS), [drawBoard, cards, roles]);
  const blockers = useMemo(() => holders(cards, roles, holds), [cards, roles, holds]);
  const chain = useMemo(() => (hovered && !dragging ? chainRole(cards, hovered, roles) : null), [cards, hovered, dragging, roles]);
  const hiddenWhy = useMemo(() => (spot ? whyHidden(cards, roles, prefs, spot) : null), [spot, cards, roles, prefs]);
  const lanes = useMemo(() => columnsOf(roles), [roles]);
  const drawn = drawBoard ? cards : NO_CARDS;
  const suggestions = useMemo(() => labelSuggestions(drawn, prefs.query, lanes), [drawn, prefs.query, lanes]);
  const assignees = useMemo(() => assigneeOptions(drawn, lanes), [drawn, lanes]);
  const milestones = useMemo(() => milestoneOptions(drawn, lanes), [drawn, lanes]);
  const outline = useMemo(() => milestoneOutline(cards, roles, hud.milestoneDone), [cards, roles, hud.milestoneDone]);
  /** The stack the drawn card `id` sits in, when it has company. */
  const stackWith = useCallback((id: string) => stackOf(view, id), [view]);
  return { cards, unheldCount, view, holds, blockers, chain, hiddenWhy, lanes, suggestions, assignees, milestones, outline, stackWith };
}
