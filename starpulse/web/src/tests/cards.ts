import type { KanbanTask } from "../features/kanban/kanbanModel";

/** A task card as the Kanban draws it: a ready card with nothing set, titled `title <id>`; `over` names what a test varies. */
export const card = (id: string, lane = "ready", over: Partial<KanbanTask> = {}): KanbanTask => ({
  id,
  title: `title ${id}`,
  lane,
  milestone: "",
  labels: [],
  assignee: "",
  dependencies: [],
  openDeps: 0,
  prs: [],
  pauseReason: "",
  live: null,
  moves: {},
  entered: 0,
  created: null,
  workableSince: null,
  machines: [],
  ...over,
});
