// The Kanban's code, held once it is in. It is not a `React.lazy` view: that suspends on its first render even when the
// code is in, and React holds the reveal back some 300 ms, over cards whose data is already read.
import type { Kanban } from "./templates/kanban/Kanban";

let held: typeof Kanban | undefined;

/** The Kanban when its code is in. */
export const kanbanView = () => held;

export const loadKanban = () => import("./templates/kanban/Kanban").then((module) => (held = module.Kanban));
