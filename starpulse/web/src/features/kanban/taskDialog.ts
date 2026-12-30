// The task dialog's code, held once it is in, as `src/kanbanView.ts` holds the Kanban's: the cards draw without it, and it
// loads behind them, or at once where the address names a task.
import { type ComponentProps, createElement, useEffect, useState } from "react";
import { needed } from "../../shared/needed";
import type { TaskView } from "./TaskView";

let held: typeof TaskView | undefined;

export const loadTaskDialog = () => import("./TaskView").then((module) => (held = module.TaskView));

/** Loads the dialog behind the cards and compiles its Markdown parser, so the first task open waits on neither. */
export const warmTaskDialog = () =>
  Promise.all([loadTaskDialog(), import("./Markdown").then((module) => module.warmMarkdown())]);

/** The dialog's component, for `TaskDialog` to draw; undefined until its code is in. */
export function useTaskDialog() {
  const [view, setView] = useState(() => held);
  useEffect(() => {
    if (!view) void needed(loadTaskDialog()).then((loaded) => setView(() => loaded));
  }, [view]);
  return view;
}

/** The task dialog drawn by `view`; nothing until that is in. */
export const TaskDialog = ({ view, ...props }: ComponentProps<typeof TaskView> & { view?: typeof TaskView }) =>
  view ? createElement(view, props) : null;
