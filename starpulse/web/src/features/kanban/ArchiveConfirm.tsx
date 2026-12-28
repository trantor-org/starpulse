// The archive confirm: a reason, warnings for the pull request it closes and the session it leaves running, and the writer's refusal.
import { archiveWarnings, postArchive } from "./archive";
import type { Roles } from "../../api";
import type { KanbanTask } from "./kanbanModel";
import { ReasonConfirm, useReason, type ReasonState } from "./ReasonConfirm";
import { lower } from "../../shared/upper";

export interface ArchiveConfirmProps extends ReasonState {
  task: KanbanTask;
  roles: Roles;
  lane: string;
}

export function ArchiveConfirm({ task, roles, lane, ...state }: ArchiveConfirmProps) {
  const { pull, session } = archiveWarnings(task, roles);
  return (
    <ReasonConfirm
      {...state}
      task={task}
      lane={lane}
      verb="Archive"
      label={
        <>
          Reason <i>· optional, saved as a task comment</i>
        </>
      }
      placeholder="e.g. superseded by the m-80 cohort; test task created by a leaked fixture"
      go={`Archive ${task.id}`}
    >
      <div>
        It leaves the board for the archive. Its file, comments and history are kept; nothing else about the task
        changes.
      </div>
      {pull && (
        <div className="warn">
          ⚠
          <span>
            Pull request{" "}
            <a href={pull.url} target="_blank" rel="noopener">
              #{pull.number}
            </a>{" "}
            is open (checks {pull.checks}). Archiving closes it.
            <span className="k3">Merge it on GitHub first if it should land.</span>
          </span>
        </div>
      )}
      {session && (
        <div className="warn">
          ⚠
          <span>
            An agent session is working this task ({session.machine} · {lower(session.state)}). Archiving does not stop
            it.
            <span className="k3">The session's next board write will be refused once the task is archived.</span>
          </span>
        </div>
      )}
    </ReasonConfirm>
  );
}

/** The confirm with its own state: it posts the archive, closes on success and, on a refusal, stays open with the reason. */
export function ArchiveDialog({
  task,
  roles,
  lane,
  close,
  archived,
}: {
  task: KanbanTask;
  roles: Roles;
  lane: string;
  close: () => void;
  archived: (reason: string) => void;
}) {
  const state = useReason({ post: (reason) => postArchive(task.id, reason), close, done: archived });
  return <ArchiveConfirm {...state} task={task} roles={roles} lane={lane} />;
}
