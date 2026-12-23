import { needed } from "../shared/needed";
// The Kanban and DAGs HUD fields load on the first snapshot, so the Star Map's first paint does not wait for their code.
type DagDataFn = (typeof import("../features/dags/dagsModel"))["dagData"];
type KanbanTasksFn = (typeof import("../features/kanban/kanbanModel"))["kanbanTasks"];
type KanbanDerivedFn = (typeof import("../features/kanban/kanbanDerived"))["kanbanDerived"];
export let dagData: DagDataFn | null = null;
export let kanbanTasks: KanbanTasksFn | null = null;
export let kanbanDerived: KanbanDerivedFn | null = null;
let hudViewsP: Promise<void> | undefined;
export const loadHudViews = (): Promise<void> =>
  (hudViewsP ??= needed(
    Promise.all([
      import("../features/dags/dagsModel"),
      import("../features/kanban/kanbanModel"),
      import("../features/kanban/kanbanDerived"),
    ]),
  ).then(([d, k, kd]) => {
    dagData = d.dagData;
    kanbanTasks = k.kanbanTasks;
    kanbanDerived = kd.kanbanDerived;
  }));
