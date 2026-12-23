// The freeze confirm: the reason the task actor records, and the writer's refusal.
import { postFreeze } from "./freeze";
import type { KanbanTask } from "./kanbanModel";
import { ReasonConfirm, useReason } from "./ReasonConfirm";

export function FreezeDialog({
  task,
  lane,
  close,
  frozen,
}: {
  task: KanbanTask;
  lane: string;
  close: () => void;
  frozen: () => void;
}) {
  const state = useReason({ post: (reason) => postFreeze(task.id, reason), required: true, close, done: frozen });
  return (
    <ReasonConfirm
      {...state}
      task={task}
      lane={lane}
      verb="Freeze"
      label="Reason"
      placeholder="e.g. waiting for the new host"
      go="Freeze"
    >
      <div>It keeps its lane. Its session halts, and none can start until you unfreeze it.</div>
    </ReasonConfirm>
  );
}
