"""The merge-intent label of a pull request, mirrored onto each task that links it through the Board's task edit."""

from collections.abc import Callable, Collection, Sequence

from starpulse.board.adapters.native.board import NativeBoard
from starpulse.board.model.acceptance import signs_off, struck
from starpulse.board.model.writes import TASK_ACTOR, Written
from starpulse.intake.receiving.port import PermanentError

__all__ = ["pull_labeller"]

#: Edits of one task tried against other writers before the delivery fails.
_ATTEMPTS = 5


def pull_labeller(
    merge_label: str,
    board: NativeBoard,
    tasks_for: Callable[[str, int], Sequence[str]],
    labels_on: Callable[[str, int], Collection[str]] | None = None,
) -> Callable[[str, int, str, bool], None]:
    """What adds (`added`) or removes `merge_label` on every task `tasks_for` names for a pull request; any other label
    is left alone. A delivery the pull request's labels now (`labels_on`) contradict is a late one and changes nothing.
    A task edited meanwhile is read again here, since a redelivery would run behind a later label event and undo it. A
    refused edit dead-letters the delivery once every other task has been written. The label is not added to a task with
    a sign-off criterion that is not struck through, whose merge is the operator's, nor where it breaks a rule of the
    board, which refuses the task actor nothing."""

    def write(task: str, added: bool) -> Written | None:
        judged = board.judge(task, {}, "", TASK_ACTOR)  # names the version the labels are read over
        if (record := board.read(task)) is None or (merge_label in record["labels"]) == added:
            return None
        if added and any(signs_off(item) and not struck(item) for item in record.get("acceptanceCriteria") or []):
            return None
        kept = [held for held in record["labels"] if held != merge_label]
        changes = {"labels": [*kept, merge_label] if added else kept}
        if added:
            beside = board.judge(task, changes, "", TASK_ACTOR, over=judged.version)
            if not (beside.ok or beside.transient):
                return None
        return board.edit(task, changes, "", actor=TASK_ACTOR, over=judged.version)

    def labelled(repository: str, number: int, label: str, added: bool) -> None:
        if label != merge_label:
            return
        tasks = tasks_for(repository, number)
        if tasks and labels_on and (merge_label in labels_on(repository, number)) != added:
            return
        refused = []
        for task in tasks:
            for _ in range(_ATTEMPTS):
                written = write(task, added)
                if written is None or not written.transient:
                    break
            if written is not None and written.transient:
                raise RuntimeError(written.output)
            if written is not None and not written.ok:
                refused.append(written.output)
        if refused:
            raise PermanentError("; ".join(refused))

    return labelled
