"""`POST /api/v1/tasks:judge`: what the board's rules say of a proposed write, over the states its caller supplies."""

from typing import TYPE_CHECKING

from starpulse.board.model.writes import TASK_ACTOR
from starpulse.contracts.api.dto.task.relations import expanded
from starpulse.contracts.api.dto.v1.judge import TaskJudgeRequestV1, TaskVerdictV1
from starpulse.views.application.commands.guard import Who, with_request
from starpulse.views.application.commands.tasks import changed_fields, create_details, record_fields

if TYPE_CHECKING:
    from starpulse.board import NativeBoard


@with_request(TaskJudgeRequestV1, "Judging a write", context=lambda board: {"keys": board.keys, "spell": board.spell})
def judge_write(request: TaskJudgeRequestV1, board: NativeBoard) -> TaskVerdictV1:
    """The verdict the write would meet; the task actor's create is judged by no rule, as its real one is."""
    proposals = board.proposals
    others = [proposals.stated(each) for each in request.tasks]
    if request.create is not None:
        writer = request.createdBy or Who(request.actor, "", "").writer
        details = create_details(request.create) | {"created_by": writer}
        written = proposals.create(request.create.title, details, request.actor, others)
    else:
        record = proposals.stated(expanded(request.task or {}))
        sent = expanded(request.changes)
        written = proposals.edit(
            record,
            changed_fields(record_fields(sent), sent, record),
            request.comment,
            request.actor,
            others,
            [each.model_dump() for each in request.pulls],
            {machine: [step.model_dump() for step in steps] for machine, steps in request.trails.items()},
            audit=request.actor == TASK_ACTOR,
        )
    return TaskVerdictV1(
        allowed=written.ok,
        reason="" if written.ok else written.output,
        rule=written.rule,
        skill=written.skill,
        warnings=list(written.warnings),
    )
