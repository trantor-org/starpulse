"""The board and runtime resources of `/api/v1`, under AIP names.

- `GET /api/v1/board`, `/doctor`, `/health` and `/harnesses`; `PATCH /api/v1/harnesses` changes what it names.
- `GET /api/v1/accounts`: the accounts in settings with each one's state; `POST /api/v1/accounts/{name}:reconnect` tries
  its route now.
- `GET /api/v1/tasks`: a page of the tasks (`view`, `pageSize`, `pageToken`, `filter`); with `Accept: text/event-stream`
  and `from`, each change past that position to a task the filter keeps.
- `GET /api/v1/tasks/{id}`: one task by UUID or key (`view`).
- `GET /api/v1/taskRelations` (`pageSize`, `pageToken`, `filter`): how tasks wait on and follow each other.
- `GET /api/v1/tasks/{id}/rows` (`pageSize`, `pageToken`, `filter`), `/moves` and `/spend`: its machine rows with their
  trails a page at a time, the verdict on each move and its spend by phase.
- `GET /api/v1/tasks/{id}/comments` (`pageSize`, `pageToken`, `filter`): a page of its comments, oldest first.
- `POST /api/v1/tasks` creates a task and `PATCH /api/v1/tasks/{id}` edits one, over the `etag` read; each answers the
  task's `BASIC` view, 202 while the task actor still has to act, and lands once per `requestId`.
- `POST /api/v1/tasks:judge` answers what the board's rules say of a proposed create, edit or move, reading the task
  states and facts the request holds in place of the stored ones, and writes nothing.
- `POST /api/v1/tasks:batchCreate` and `:batchUpdate` create or edit up to 25 tasks, all of them or none, 202 while the
  task actor still has to act on any of them.
- `POST /api/v1/tasks/{id}:link` and `:unlink` hand the pull request link ask to the task actor, wait for it and answer
  whether it wrote.
- `POST /api/v1/tasks/{id}:finishPhase` ends the task's phase and answers 202 with the `BASIC` view.
- `POST /api/v1/tasks/{id}:start` and `:restart` hand the request to the task actor and answer 202 with the `BASIC`
  view.
- `POST /api/v1/tasks/{id}:take` asks the task actor to hold the task for the session that sends it, waits and answers
  that session's row, else 409.
- `DELETE /api/v1/tasks/{id}` (`reason`) archives a task and `POST :undelete` restores it, by whom the
  `X-StarPulse-Writer` header names; an agent's DELETE asks the task actor and answers 202. A Done task answers 409.
- `GET /api/v1/tasks/{id}/record`: the `FULL` view, rows, moves, milestone, linked docs and actor faults at
  once, as a task's open draws.
- `GET /api/v1/stream?from=<position>`: the health, each Task change past `from`, with `sessions=true`, each session
  and, with `accounts=true`, each account, on one connection.
- `GET /api/v1/spend` (`view`, `pageSize`, `pageToken`, `filter`): a page of what each finished task spent beside its
  norm, oldest finish first, or with a `taskId` filter what one task did, open or finished;
  `GET /api/v1/tasks/-/spend` is its older path.
- `GET /api/v1/taskSpend` (`pageSize`, `pageToken`, `filter`): a page of the spend against the norm that completed tasks
  settled with in the last 30 days, a row per task with a norm, oldest completion first.
- `GET /api/v1/tasks/{id}/workspace`: the task's workspace record; 404 for a task with none.
- `GET /api/v1/actor/history` (`pageSize`, `pageToken`, `filter`): a page of what the task actor did, newest first;
  `GET /api/v1/actionRuns` is its older path.
- `GET /api/v1/sessions`: a page of the sessions (`pageSize`, `pageToken`, `filter`); with `stream=true`, each session the
  filter keeps as it stands and then as its state changes.
- `POST /api/v1/sessions/{id}:report` records what a session says of itself, 202 once the event stream holds it, and
  `:collect` answers the messages waiting for it and marks them delivered.
- `POST /api/v1/sessions:hook?harness=` takes a harness's hook input as it wrote it (`sessions.hook`).
- `POST /api/v1/accounts/{name}:reportUsage` takes the usage an account's status line posts.
- `GET /api/v1/alertOwnerTasks` (`pageSize`, `pageToken`): the open tasks that answer an alert.
- `GET /api/v1/scheduler`: the status, or with `Accept: text/event-stream` and `from` each status after that position.
"""

from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from functools import partial
from operator import attrgetter
from typing import TYPE_CHECKING, Any, NamedTuple, get_args

from opentelemetry import trace
from pydantic import TypeAdapter
from pydantic_core import to_json
from starlette.requests import Request
from starlette.responses import Response

from starpulse.board.model import declared_views
from starpulse.contracts.api.declared import BODIES, PAGE_SIZE, Op
from starpulse.contracts.api.dto.errors import NoRecord, NoScheduler, NotHere, Unimplemented
from starpulse.contracts.api.dto.policy_definition import ACTION_KINDS
from starpulse.contracts.api.dto.report import ReadyReport
from starpulse.contracts.api.dto.requests import (
    StreamRequest,
    TaskFinishPhaseRequest,
    TaskRestartRequest,
    TaskStartRequest,
)
from starpulse.contracts.api.dto.stream import StreamEventV1
from starpulse.contracts.api.dto.task.record import TaskRecordV1
from starpulse.contracts.api.dto.v1.accounts import AccountsV1, AccountV1
from starpulse.contracts.api.dto.v1.action_runs import ActionRunListV1
from starpulse.contracts.api.dto.v1.actor_history import ActorHistoryRequestV1, ActorHistoryV1
from starpulse.contracts.api.dto.v1.judge import TaskJudgeRequestV1, TaskVerdictV1
from starpulse.contracts.api.dto.v1.records import AlertOwnerTaskListRequestV1
from starpulse.contracts.api.dto.v1.sessions import SessionReportV1
from starpulse.contracts.api.dto.v1.shared import (
    BoardReadV1,
    HarnessesRequestV1,
    HarnessesV1,
    InvalidFilter,
    NotReady,
    SchedulerReadV1,
    SessionListRequestV1,
    SessionsV1,
    SessionV1,
)
from starpulse.contracts.api.dto.v1.tasks import (
    BatchCreateRequestV1,
    BatchUpdateRequestV1,
    CommentListRequestV1,
    CommentsV1,
    CreateRequestV1,
    MachineTaskListRequestV1,
    TaskChangeV1,
    TaskLinkAnswerV1,
    TaskLinkRequestV1,
    TaskListRequestV1,
    TaskPatchRequestV1,
    TaskReadRequestV1,
    TaskRelationListRequestV1,
    TaskSpendListRequestV1,
    TaskSpendListV1,
    TaskSpendRecordDetailV1,
    TaskSpendRecordListRequestV1,
    TaskSpendRecordListV1,
    TaskSpendRecordV1,
    TaskSpendV1,
    TaskStreamRequestV1,
    TaskSwitchRequestV1,
    TaskTakeRequestV1,
)
from starpulse.contracts.api.dto.v1.workspace import WorkspaceV1
from starpulse.contracts.requests.filters import COMPARISONS, EQUALS, ORDERS, Takes, Term, holds, read_filter
from starpulse.contracts.requests.writer import CLOUD
from starpulse.contracts.requests.writer import HEADER as WRITER_HEADER
from starpulse.contracts.sessions.harness import Harness
from starpulse.contracts.values.spelling import spelled
from starpulse.contracts.values.store_values import ActionOutcome
from starpulse.event_log.asks import link_events, start_intents
from starpulse.event_log.database.pinned import pin
from starpulse.event_log.store.actor_history import ACTOR_FAULT, ActorHistory
from starpulse.event_log.store.workspaces import WorkspaceRecords
from starpulse.sessions import hook_rules
from starpulse.views.adapters.inbound.api import (
    alert_owners,
    board,
    page_stream,
    scheduler,
    sessions,
)
from starpulse.views.adapters.inbound.api.answering import (
    answers,
    client,
    on_worker,
    query,
    seams,
)
from starpulse.views.adapters.inbound.api.streams import or_events
from starpulse.views.adapters.inbound.api.table import ApiRoute, ReadRoute, WriteRoute
from starpulse.views.adapters.inbound.api.tasks import (
    accepted_of,
    beside_task,
    history_key,
    made_by,
    moves,
    onto_of,
    spend_of,
    stream_position,
)
from starpulse.views.adapters.inbound.api.v1_records import kinds_of, viewed
from starpulse.views.adapters.inbound.api.writing import (
    encoded,
    etagged,
    recorded,
    returned,
    returned_then,
    whole,
)
from starpulse.views.adapters.inbound.compression import Encoded
from starpulse.views.application.commands.guard import checked_query
from starpulse.views.application.commands.judging import judge_write
from starpulse.views.application.commands.links import ask_link_v1
from starpulse.views.application.commands.moves import start_task
from starpulse.views.application.commands.phases import finish_phase
from starpulse.views.application.commands.restarts import ask_restart
from starpulse.views.application.commands.settings import put_harnesses
from starpulse.views.application.commands.starts import take_task
from starpulse.views.application.commands.switches import switch_account
from starpulse.views.application.commands.tasks import Into, located
from starpulse.views.application.commands.tasks_v1 import (
    Answer,
    archive_task_v1,
    batch_create_v1,
    batch_update_v1,
    create_task_v1,
    edit_task_v1,
    restore_task_v1,
)
from starpulse.views.application.queries.list_filter import RULES, TAKES
from starpulse.views.application.queries.machine_rows import task_rows, v1_rows
from starpulse.views.application.queries.page_tokens import NAMED, page_place, page_token
from starpulse.views.application.queries.record_reads_v1 import MAX_COMMENTS, list_comments
from starpulse.views.application.queries.task import filter as task_filter
from starpulse.views.application.queries.task.list_v1 import MAX_TASKS, TaskChangesV1, TaskViews
from starpulse.views.application.queries.task.relations import MAX_RELATIONS, task_relations
from starpulse.views.application.queries.task.spend_list import task_spend_rows
from starpulse.views.model.encoding import encode
from starpulse.views.model.machine_shape import BOARD

if TYPE_CHECKING:  # annotation only
    from starpulse.views.adapters.inbound.api.routing import Api

_tracer = trace.get_tracer("starpulse")
#: A `pageToken`'s parts: the session and harness the page ended on, and its filter.
_TOKEN = TypeAdapter(tuple[str, str, str])
#: The most sessions, machine rows, action runs or settled tasks one answer holds.
_MAX_SIZE = 250
_TIMED = (*EQUALS, *ORDERS)
#: What the filter of each list below takes, by field.
_SESSION_FIELDS = {
    "session": Takes(COMPARISONS, "with this id"),
    "harness": Takes(COMPARISONS, "of this harness", (*Harness, CLOUD)),
    "taskId": Takes((*EQUALS, ":"), "holding this task"),
    "state": Takes(COMPARISONS, "in this state", get_args(SessionV1.model_fields["state"].annotation)),
    "lastTurnOn": Takes(_TIMED, "whose last turn was then", datetime),
}
_ROW_FIELDS = {
    "machine": Takes(COMPARISONS, "on this machine"),
    "key": Takes(COMPARISONS, "with this key"),
    "taskId": Takes(COMPARISONS, "of the task with this id"),
    "state": Takes(COMPARISONS, "in this state of their machine"),
    "activeOn": Takes(_TIMED, "last active then", datetime),
}
#: What the document says of a filter whose text fields take every comparison.
_TEXT_RULE = (
    "On a text field, `:` keeps a value that contains the text, and `<`, `<=`, `>` and `>=` compare alphabetically."
)
#: A machine rows `pageToken`'s parts: where `_row_order` puts the page's last row, and its filter.
_ROW_TOKEN = TypeAdapter(tuple[bool, str, str, str])
#: A `FULL` spend record holds its phases, so fewer of them are answered at once.
_MAX_FULL_SPEND_RECORDS = 50
_TASK_SPEND_FIELDS = {
    "completedOn": Takes(_TIMED, "of tasks finished then", datetime),
    "normRatio": Takes(_TIMED, "at this multiple of the norm", float),
}
#: `GET /api/v1/spend` also reads one task, which the stored records it lists may not hold.
_SPEND_FIELDS = {"taskId": Takes(("=",), "of this task, open or finished"), **_TASK_SPEND_FIELDS}
#: A task spend `pageToken`'s parts: the completion time and task the page ended on, and its filter.
_TASK_SPEND_TOKEN = TypeAdapter(tuple[datetime, str, str])


_ACTOR_HISTORY_FIELDS = {
    "taskId": Takes(COMPARISONS, "on this task"),
    "policy": Takes(COMPARISONS, "of this policy"),
    "rule": Takes(COMPARISONS, "of this rule"),
    "action": Takes(COMPARISONS, "of this kind of action", (*ACTION_KINDS, ACTOR_FAULT)),
    "outcome": Takes(COMPARISONS, "with this outcome", tuple(map(str, ActionOutcome))),
    "startedOn": Takes(_TIMED, "started then", datetime),
}
#: The same fields under the names the deprecated `actionRuns` takes.
_ACTION_RUN_FIELDS = {"kind" if name == "action" else name: takes for name, takes in _ACTOR_HISTORY_FIELDS.items()}


class _Wrote(NamedTuple):
    """What a task write that answers the task's view did: its status and the task's key."""

    status: int
    task: str


def _views(api: Api) -> TaskViews:
    board = api.board
    return TaskViews(api.feed, board.read_owned, board.comments_of, api.history.engine, board.read_full)


@answers("v1_tasks")
def task_page(request: Request) -> Encoded:
    api = seams(request)
    asked = checked_query(TaskListRequestV1, viewed(request))
    span = trace.get_current_span()
    span.set_attribute("starpulse.query_shape", ",".join(sorted(asked.model_fields_set)) or "none")
    page = _views(api).page(
        asked,
        partial(stream_position, api),
        lambda rows: span.set_attribute("starpulse.rows", rows),
        _tracer.start_as_current_span,
    )
    # gzipped here at the fast level, not by the middleware at 6: a 250-Task page took 18 ms of CPU at 6 and 7 ms at 1,
    # for a body a fifth larger
    return Encoded.if_accepted(page, request.headers.get("accept-encoding"))


@answers("v1_task_relations")
def task_relations_read(request: Request) -> Encoded:
    api = seams(request)
    asked = checked_query(TaskRelationListRequestV1, query(request))
    page = task_relations(asked, api.feed, partial(stream_position, api))
    return Encoded.if_accepted(page, request.headers.get("accept-encoding"))


def task_changes(request: Request) -> Response:
    api = seams(request)
    asked = checked_query(TaskStreamRequestV1, query(request))
    return api.streams.summary_changes(request, asked.from_, TaskChangesV1(asked, api.feed).change)


@answers("v1_task")
def task_read(request: Request) -> Encoded:
    api = seams(request)
    asked = checked_query(TaskReadRequestV1, viewed(request))
    with api.feed.pinned():
        key = located(api.feed, request.path_params["id"])[0]
        return Encoded(_views(api).one(key, asked.view), None)


@answers("v1_task_comments")
def task_comments_read(request: Request) -> CommentsV1:
    api = seams(request)
    asked = checked_query(CommentListRequestV1, query(request))
    with api.feed.one_answer():
        key = located(api.feed, request.path_params["id"])[0]
        return list_comments(asked, api.board, api.feed.uuids([key])[key])


@answers("v1_task_record")
def task_record_read(request: Request) -> TaskRecordV1:
    api = seams(request)
    with api.feed.one_answer():
        key = located(api.feed, request.path_params["id"])[0]
        if (opened := api.board.read_opened(key)) is None:
            raise NoRecord(task=key).refused()
        record, milestone = opened
        task = _views(api).full(key, record)
        beside = beside_task(api, key, milestone, task["documentation"])
        beside["rows"] = v1_rows(beside["rows"], api.feed, {key: task["id"]})
    return TaskRecordV1.model_validate({"task": task} | beside)


@answers("v1_task_workspace")
def task_workspace_read(request: Request) -> WorkspaceV1:
    api = seams(request)
    with api.feed.pinned_rows():
        key = located(api.feed, request.path_params["id"])[0]
    if (record := WorkspaceRecords(api.history.engine).read(key)) is None:
        raise NotHere(noun="task with a workspace", ref=key).refused()
    return WorkspaceV1.model_validate(record)


@answers("v1_task_rows")
def task_rows_read(request: Request) -> Encoded:
    api = seams(request)
    asked = checked_query(MachineTaskListRequestV1, query(request))
    groups = _parsed(asked.filter, _ROW_FIELDS)
    after = page_place(asked.pageToken, asked.filter, _ROW_TOKEN)[:3] if asked.pageToken else None
    position = stream_position(api)  # before the rows: a change after it is replayed, none is missed
    with api.feed.pinned_rows():
        found = task_rows(request.path_params["id"], api.feed, partial(made_by, api), _only_machine(groups))
        found = v1_rows(found, api.feed)
    rows = sorted((row for row in found if _kept(row, groups, _row_meets)), key=_row_order)
    page, token = _paged(rows, _row_order, after, asked.pageSize, asked.filter)
    body = {"position": position, "rows": page, "nextPageToken": token, "totalSize": len(rows)}
    return Encoded(to_json(body), None)


def _only_machine(groups: list[list[Term]]) -> str | None:
    """The one machine every row `groups` keeps is on, None where they name no single one."""
    alone = (str(g[0].value) for g in groups if len(g) == 1 and (g[0].field, g[0].op) == ("machine", "="))
    return next(alone, None)


def _row_order(row: dict[str, Any]) -> tuple[bool, str, str]:
    """The Board's row first, then by machine."""
    return row["machine"] != BOARD, row["machine"], row["key"]


def _row_meets(row: dict[str, Any], term: Term) -> bool:
    timed = _ROW_FIELDS[term.field].holds is datetime
    held = datetime.fromisoformat(row[term.field]) if timed else row.get(term.field)
    if term.field == "state" and isinstance(held, str):  # a state its machine declares, named in any spelling
        term = term._replace(value=spelled(term.value, (held,)))
    return holds(term, held)


@answers("v1_task_spend")
def task_spend(request: Request) -> Encoded:
    name = request.path_params["id"]
    if (body := spend_of(seams(request), name)) is None:
        raise NotHere(noun="task", ref=name).refused()
    TaskSpendV1.model_validate_json(body)  # the database built it: it is checked, and sent as built
    return Encoded(body, None)


@answers("v1_task_spend_records")
def task_spend_records(request: Request) -> TaskSpendRecordListV1:
    return _spend_records(request, _TASK_SPEND_FIELDS)


@answers("v1_task_spend_records")
def spend_list(request: Request) -> TaskSpendRecordListV1:
    return _spend_records(request, _SPEND_FIELDS)


def _spend_records(request: Request, takes: Mapping[str, Takes]) -> TaskSpendRecordListV1:
    api = seams(request)
    asked = checked_query(TaskSpendRecordListRequestV1, viewed(request))
    groups = _parsed(asked.filter, takes)
    terms = [term for group in groups for term in group]
    one_task = any(term.field == "taskId" for term in terms)
    if one_task and len(terms) > 1:
        raise InvalidFilter(filter=asked.filter, fault="taskId names one task and joins no other comparison").refused()
    if api.services.telemetry is None:
        raise Unimplemented(error="this server collects no harness telemetry").refused()
    after = page_place(asked.pageToken, asked.filter, _TASK_SPEND_TOKEN)[:2] if asked.pageToken else None
    full = asked.view == "FULL"
    if one_task:
        body = spend_of(api, str(terms[0].value))
        record = TaskSpendRecordDetailV1 if full else TaskSpendRecordV1
        spent = [record.model_validate_json(body)] if body else []
        return TaskSpendRecordListV1(spend=spent, nextPageToken="", totalSize=len(spent))
    size = min(asked.pageSize or PAGE_SIZE, _MAX_FULL_SPEND_RECORDS if full else _MAX_SIZE)
    # one past the page: whether more follow
    rows, total = api.services.telemetry.spend_records(groups, after, size + 1, api.clock(), phases=full)
    token = ""
    if len(rows) > size:
        token = page_token((rows[size - 1]["completedOn"], rows[size - 1]["taskId"]), asked.filter)
    return TaskSpendRecordListV1.model_validate({"spend": rows[:size], "nextPageToken": token, "totalSize": total})


@answers("v1_task_spend_list")
def task_spend_list(request: Request) -> TaskSpendListV1:
    api = seams(request)
    asked = checked_query(TaskSpendListRequestV1, query(request))
    groups = _parsed(asked.filter, _TASK_SPEND_FIELDS)
    if api.services.telemetry is None:
        raise Unimplemented(error="this server collects no harness telemetry").refused()
    after = page_place(asked.pageToken, asked.filter, _TASK_SPEND_TOKEN)[:2] if asked.pageToken else None
    size = min(asked.pageSize or PAGE_SIZE, _MAX_SIZE)
    rows, total, more = task_spend_rows(api.history.finished_spend, groups, after, size)
    token = page_token((rows[-1]["completedOn"], rows[-1]["taskId"]), asked.filter) if more else ""
    return TaskSpendListV1.model_validate({"items": rows, "nextPageToken": token, "totalSize": total})


@answers("v1_actor_history")
def actor_history_read(request: Request) -> ActorHistoryV1:
    entries, paging = _actor_entries(request, _ACTOR_HISTORY_FIELDS, "action")
    return ActorHistoryV1.model_validate({"history": entries} | paging)


@answers("v1_action_runs")
def action_run_list(request: Request) -> ActionRunListV1:
    entries, paging = _actor_entries(request, _ACTION_RUN_FIELDS, "kind")
    return ActionRunListV1.model_validate({"items": entries} | paging)


def _actor_entries(
    request: Request, takes: dict[str, Takes], action_field: str
) -> tuple[list[dict[str, Any]], dict[str, str | int]]:
    """The entries asked for, each naming what was done under `action_field`, with the next token and the total."""
    asked = checked_query(ActorHistoryRequestV1, query(request))
    groups = _parsed(asked.filter, takes)
    after = page_place(asked.pageToken, asked.filter, NAMED)[0] if asked.pageToken else None
    size = min(asked.pageSize or PAGE_SIZE, _MAX_SIZE)
    history = ActorHistory(seams(request).history.engine)
    rows, total = history.page(groups, after, size + 1)  # one past: whether another follows
    token = page_token((rows[size - 1]["id"],), asked.filter) if len(rows) > size else ""
    entries = [
        {
            "id": row["id"],
            "taskId": row["task_id"],
            action_field: row["kind"],
            "policy": row["policy"],
            "policyVersion": row["policy_version"],
            "rule": row["rule"],
            "outcome": row["outcome"],
            "reason": row["reason"],
            "startedOn": row["started_on"],
            "endedOn": row["ended_on"],
        }
        for row in rows[:size]
    ]
    return entries, {"nextPageToken": token, "totalSize": total}


@answers("v1_board")
def board_read(request: Request) -> BoardReadV1:
    feed = seams(request).feed
    machine = feed.machines.get("board", {})
    states = [
        {"id": state["id"], "label": feed.roles.label_of(state["id"]), "ended": state["final"]}
        for state in machine.get("states", [])
    ]
    views = declared_views.served(machine.get("views", {}))
    return BoardReadV1.model_validate(
        {
            "taskPrefix": board.task_prefix(feed),
            "roles": feed.roles.wire(),
            "phaseMachine": feed.phase_machine,
            "states": states,
            "views": views,
        }
    )


@answers("ready")
def ready(request: Request) -> ReadyReport:
    judge = seams(request).services.ready
    report = ReadyReport.model_validate(judge()) if judge else ReadyReport(ready=True, components={})
    if not report.ready:
        raise NotReady(components=report.components, migration=report.migration).refused()
    return report


@answers("v1_accounts")
def accounts(request: Request) -> AccountsV1:
    kept = seams(request).services.accounts
    listed = kept.records() if kept else []
    return AccountsV1.model_validate({"accounts": listed, "items": listed})


def reconnect_account(request: Request) -> AccountV1:
    kept, name = seams(request).services.accounts, request.path_params["name"]
    if not kept or (record := kept.reconnect(name)) is None:
        raise NotHere(noun="account", ref=name, known=kept.names() if kept else []).refused()
    return AccountV1.model_validate(record)


def _harnesses_body(kept: dict[str, Any]) -> HarnessesV1:
    return etagged(HarnessesV1, kept, include={"tiers", "harnesses"})


@answers("v1_harnesses")
def harnesses(request: Request) -> HarnessesV1:
    kept = seams(request).services.harness_config()
    return _harnesses_body(kept.as_json() if kept else {"tiers": [], "harnesses": []})


@answers("v1_scheduler")
def scheduler_status(request: Request) -> SchedulerReadV1:
    api = seams(request)
    if (running := api.services.scheduler) is None:
        raise NoScheduler().refused()
    return SchedulerReadV1.model_validate(scheduler.status_at(api, running))


@answers("v1_sessions")
def session_page(request: Request) -> SessionsV1:
    api = seams(request)
    asked = checked_query(SessionListRequestV1, query(request))
    groups = _filtered(api, asked.filter)
    after = page_place(asked.pageToken, asked.filter, _TOKEN)[:2] if asked.pageToken else None
    position = api.snapshots.position()  # before the rows, so no change made after the read is older than it
    rows = sorted(_rows(api, groups), key=_order)
    page, token = _paged(rows, _order, after, asked.pageSize, asked.filter)
    return SessionsV1.model_validate(
        {"sessions": page, "nextPageToken": token, "totalSize": len(rows), "position": position}
    )


def session_changes(request: Request) -> Response:
    api = seams(request)
    groups = _filtered(api, checked_query(SessionListRequestV1, query(request)).filter)
    told: set[tuple[str, ...]] = set()  # sent as kept: each is sent once more when the filter drops it

    def render(row: dict[str, Any]) -> str | None:
        session = _order(row)
        if _kept(row, groups, _meets):
            told.add(session)
        elif session in told:
            told.discard(session)
        else:
            return None
        return _sent(row)

    current = lambda: _read(api, groups)  # noqa: E731
    return api.streams.session_changes(request, current, render)


def _sent(row: dict[str, Any]) -> str:
    """One session as a stream sends it."""
    return encode("v1_session_change", _named(row)).decode()


def _sent_account(record: dict[str, Any]) -> str:
    """One account as a stream sends it."""
    return encode("v1_account", record).decode()


def _changes_from(api: Api, position: int) -> Callable[[int, str, dict], bytes | None]:
    return TaskChangesV1(TaskStreamRequestV1.model_validate({"from": position}), api.feed).change


async def followed_stream(request: Request) -> Response:
    return await on_worker(request, lambda: page_stream.followed(request, _changes_from, _sent, _sent_account))


async def session_read(request: Request) -> Response:
    if request.method == "GET" and sessions.streams_asked(request.query_params.get("stream", "")):
        return await on_worker(request, lambda: session_changes(request))
    return await session_page(request)


def _parsed(text: str, takes: Mapping[str, Takes]) -> list[list[Term]]:
    """The terms of `text` over the fields of `takes`; raises its 400."""
    try:
        return read_filter(text, takes)
    except ValueError as fault:
        raise InvalidFilter(filter=text, fault=str(fault)).refused() from fault


def _paged[Row](
    rows: list[Row], order: Callable[[Row], tuple], after: tuple | None, size: int | None, text: str
) -> tuple[list[Row], str]:
    """The page of `rows`, sorted by `order`, that follows `after`, and the token of the next, empty on the last."""
    rest = [row for row in rows if after is None or order(row) > after]
    page = rest[: min(size or PAGE_SIZE, _MAX_SIZE)]
    return page, page_token(order(page[-1]), text) if len(rest) > len(page) else ""


def _filtered(api: Api, text: str) -> list[list[Term]]:
    """The terms of `text`, a task named by its key; raises its 400."""
    return [[_keyed(api, term) for term in group] for group in _parsed(text, _SESSION_FIELDS)]


def _keyed(api: Api, term: Term) -> Term:
    return term._replace(value=history_key(term.value, api.feed)) if term.field == "taskId" else term


def _names_task(term: Term) -> bool:
    return term.field == "taskId" and term.op in ("=", ":")


def _read(api: Api, groups: list[list[Term]]) -> list[dict[str, Any]]:
    """The sessions a filter may keep: those listed with no task named, and those of each task it names, an archived
    one's among them; only the named tasks' where a group of it names nothing else."""
    only = next((group for group in groups if all(map(_names_task, group))), None)
    named = [term.value for group in ([only] if only else groups) for term in group if _names_task(term)]
    tasks = named if only else [None, *named]
    found = {_order(row): row for task in tasks for row in sessions.rows(api, task)}
    return list(found.values())


def _rows(api: Api, groups: list[list[Term]]) -> list[dict[str, Any]]:
    return [_named(row) for row in _read(api, groups) if _kept(row, groups, _meets)]


def _named(row: dict[str, Any]) -> dict[str, Any]:
    task = row["task"]
    return {
        "session": row["session"],
        "harness": row["harness"],
        "taskId": task["uuid"] if task else None,
        "state": row["state"],
        "lastTurnOn": row["lastTurnAt"],
        **{
            name: row[name]
            for name in ("settledOn", "endedOn", "stopsOn", "account", "terminal", "unreachable", "abilities")
        },
    }


def _kept(row: dict[str, Any], groups: list[list[Term]], meets: Callable[[dict[str, Any], Term], bool]) -> bool:
    return all(any(meets(row, term) for term in group) for group in groups)


def _meets(row: dict[str, Any], term: Term) -> bool:
    task = row["task"]
    if term.field == "taskId":  # a task is named by its UUID or its key
        return (term.value in (task or {}).values()) == (term.op != "!=")
    if term.field == "lastTurnOn":
        return holds(term, row["lastTurnAt"] and datetime.fromisoformat(row["lastTurnAt"]))
    return holds(term, row[term.field])


def _order(row: dict[str, Any]) -> tuple[str, str]:
    return row["session"], row["harness"]


def routes(api: Api) -> list[ApiRoute]:
    settings = api.services.harness_settings
    feed, services, assign = api.feed, api.services, api.board.assign
    onto = onto_of(api)
    into = Into(feed, api.board, services.dispatch, services.entrypoint, services.live, accepted_of(services))

    def view(task: str) -> bytes:
        with feed.pinned_rows():
            return _views(api).one(task, "BASIC")

    def views(tasks: Sequence[str]) -> list[bytes]:
        return _views(api).cards(tasks)

    def create(request: Request) -> Answer:
        return create_task_v1(client(request), whole(request), into, view)

    def judge(request: Request) -> TaskVerdictV1:
        return judge_write(client(request), whole(request), api.board)

    def batch_create(request: Request) -> Answer:
        return batch_create_v1(client(request), whole(request), into, views)

    def batch_update(request: Request) -> Answer:
        return batch_update_v1(client(request), whole(request), onto, views)

    def edit(request: Request) -> Answer:
        with pin(feed.engine), pin(api.history.engine):  # its reads check out one connection between them
            task = feed.locate(request.path_params["id"])[0]
            return edit_task_v1(client(request), whole(request), task, onto, view)

    def link(event: str, request: Request) -> TaskLinkAnswerV1:
        token = request.path_params["id"]  # the actor resolves it, and answers an unknown one with a refusal
        return ask_link_v1(client(request), whole(request), token, services.ask_link, event)

    def take(request: Request) -> SessionV1:
        task = feed.locate(request.path_params["id"])[0]
        row = take_task(client(request), whole(request), task, services.ask_take, services.sessions)
        return SessionV1.model_validate(_named(row))

    def switch_account_route(request: Request) -> SessionV1:
        task = feed.locate(request.path_params["id"])[0]
        row = switch_account(client(request), whole(request), task, feed, services.ask_switch, services.sessions)
        return SessionV1.model_validate(_named(row))

    def start(request: Request) -> _Wrote:
        task = feed.locate(request.path_params["id"])[0]
        sent, harnesses = whole(request), services.harness_config()
        start_task(client(request), sent, task, feed, assign, services.ask_start, harnesses, live=services.live)
        return _Wrote(202, task)

    def restart(request: Request) -> _Wrote:
        task = feed.locate(request.path_params["id"])[0]
        ask_restart(
            client(request), whole(request), task, feed, services.restarts, services.ask_restart, services.restart_asked
        )
        return _Wrote(202, task)

    def finish(request: Request) -> _Wrote:
        task = feed.locate(request.path_params["id"])[0]
        finish_phase(client(request), whole(request), task, feed, kinds_of(api), services.record_phase)
        return _Wrote(202, task)

    def archive(request: Request) -> _Wrote:
        task, writer = feed.locate(request.path_params["id"])[0], request.headers.get(WRITER_HEADER, "").strip()
        reason = query(request).get("reason", [None])[-1]
        return _Wrote(archive_task_v1(writer, reason, task, onto), task)

    def undelete(request: Request) -> _Wrote:
        task = feed.locate(request.path_params["id"])[0]
        restore_task_v1(request.headers.get(WRITER_HEADER, "").strip(), task, onto)
        return _Wrote(200, task)

    def viewed_task(made: _Wrote) -> Answer:
        return Answer(made.status, view(made.task))

    def change(request: Request) -> HarnessesV1:
        sent = whole(request)
        written = put_harnesses(client(request), sent, settings, api.services.scheduler, HarnessesRequestV1)
        return _harnesses_body(written.model_dump(exclude_unset=True))

    event_stream = ("200", "text/event-stream")
    asked = ("202", "application/json")
    return [
        WriteRoute(
            "/v1/tasks/{id:path}:link",
            ("POST",),
            returned("v1_task_link", partial(link, link_events.EVENT), keeps=attrgetter("written")),
            op=Op(
                "Link task",
                BODIES["v1_task_link"],
                TaskLinkRequestV1,
                description="Link a pull request to a task, and answer whether the task actor wrote it",
            ),
        ),
        WriteRoute(
            "/v1/tasks/{id:path}:unlink",
            ("POST",),
            returned("v1_task_link", partial(link, link_events.UNREQUESTED), keeps=attrgetter("written")),
            op=Op(
                "Unlink task",
                BODIES["v1_task_link"],
                TaskLinkRequestV1,
                description="Remove a pull request's link from a task, and answer whether the task actor removed it",
            ),
        ),
        WriteRoute(
            "/v1/tasks/{id:path}:take",
            ("POST",),
            returned("v1_task_take", take),
            op=Op(
                "Take task",
                BODIES["v1_task_take"],
                TaskTakeRequestV1,
                description="Give the task to a session a person opened, on its own report: refused while the task has a session",
            ),
        ),
        WriteRoute(
            "/v1/tasks/{id:path}:switchAccount",
            ("POST",),
            returned("v1_task_switch_account", switch_account_route),
            op=Op(
                "Switch task account",
                BODIES["v1_task_switch_account"],
                TaskSwitchRequestV1,
                description="Restart the task's session on another account and answer the new session",
            ),
            wait_s=start_intents.SWITCH_WAIT_S,
        ),
        WriteRoute(
            "/v1/tasks/{id:path}:start",
            ("POST",),
            encoded(start, read=viewed_task),
            op=Op(
                "Start task",
                BODIES["v1_task_start"],
                TaskStartRequest,
                status=("202",),
                description="Hand a task's session start to the task actor, which launches it and pins it as the holder",
            ),
        ),
        WriteRoute(
            "/v1/tasks/{id:path}:restart",
            ("POST",),
            encoded(restart, read=viewed_task),
            op=Op(
                "Restart task",
                BODIES["v1_task_restart"],
                TaskRestartRequest,
                status=("202",),
                description="Stop a task's idle session and resume it under its own id",
            ),
        ),
        WriteRoute(
            "/v1/tasks/{id:path}:finishPhase",
            ("POST",),
            encoded(finish, read=viewed_task),
            op=Op(
                "Finish task phase",
                BODIES["v1_task_finish_phase"],
                TaskFinishPhaseRequest,
                status=("202",),
                description="End a Task's phase with its one outcome",
            ),
        ),
        WriteRoute(
            "/v1/tasks/{id:path}:undelete",
            ("POST",),
            encoded(undelete, read=viewed_task),
            op=Op(
                "Undelete task",
                BODIES["v1_task_archive"],
                query=("requestId",),
                writer=True,
                description="Restore an archived task",
            ),
        ),
        WriteRoute(
            "/v1/tasks/{id:path}",
            ("DELETE",),
            encoded(archive, read=viewed_task),
            op=Op(
                "Delete task",
                BODIES["v1_task_archive"],
                query=("reason", "requestId"),
                extra=(
                    (
                        "202",
                        "application/json",
                        "The archive was only asked for: the task actor carries it out, and the task is still open",
                    ),
                ),
                writer=True,
                description="Archive a task that is not Done: an agent's archive only asks the task actor",
            ),
        ),
        ReadRoute(
            "/v1/tasks",
            or_events(task_page, task_changes),
            frozenset(TaskListRequestV1.model_fields) | {"from"},
            op=Op(
                "List tasks",
                BODIES["v1_tasks"],
                extra=(
                    (
                        *event_stream,
                        "The page as JSON; with `Accept: text/event-stream` and `from`: one `next` event holding a "
                        "`TaskChangeV1` for each change past that position to a task the filter keeps. `pageSize`, `pageToken` "
                        "and `view` are not read, and a task an edit takes out of the filter is sent no change",
                        TaskChangeV1,
                    ),
                ),
                description="A page of the tasks a filter keeps, in the BASIC or FULL view. A BASIC task leaves out "
                "`dependencies`: a task's own read holds them, and `GET /api/v1/taskRelations` those of many.",
                takes=task_filter.TAKES,
                rule=task_filter.RULE,
                most=MAX_TASKS,
            ),
        ),
        ReadRoute(
            "/v1/taskRelations",
            task_relations_read,
            frozenset(TaskRelationListRequestV1.model_fields),
            op=Op(
                "List task relations",
                BODIES["v1_task_relations"],
                description="A page of how tasks wait on and follow each other, one row for each pair and type",
                takes=TAKES["taskRelations"],
                rule=RULES["taskRelations"],
                most=MAX_RELATIONS,
            ),
        ),
        ReadRoute(
            "/v1/tasks/{id}",
            task_read,
            frozenset(TaskReadRequestV1.model_fields),
            op=Op(
                "Get task",
                BODIES["v1_task"],
                description="A task by its UUID or key, an archived one's too, in the BASIC or FULL view",
            ),
        ),
        WriteRoute(
            "/v1/tasks",
            ("POST",),
            encoded(create, keyed=False),
            op=Op(
                "Create task",
                BODIES["v1_task_written"],
                CreateRequestV1,
                status=("201",),
                extra=((*asked, "The task is created, and the task actor still has to act on its claim"),),
            ),
        ),
        WriteRoute(
            "/v1/tasks:judge",
            ("POST",),
            returned("v1_task_verdict", judge, keyed=False),
            op=Op(
                "Judge task",
                BODIES["v1_task_verdict"],
                TaskJudgeRequestV1,
                description="Judge a proposed create, edit or move by the board's rules over the states given, writing nothing",
            ),
        ),
        WriteRoute(
            "/v1/tasks:batchCreate",
            ("POST",),
            encoded(batch_create, keyed=False),
            op=Op(
                "Batch create tasks",
                BODIES["v1_tasks_written"],
                BatchCreateRequestV1,
                status=("201",),
                extra=(
                    (*asked, "The tasks are created, and the task actor still has to act on the claim of one or more"),
                ),
                description="Create many tasks, all or none",
            ),
        ),
        WriteRoute(
            "/v1/tasks:batchUpdate",
            ("POST",),
            encoded(batch_update, keyed=False),
            op=Op(
                "Batch update tasks",
                BODIES["v1_tasks_written"],
                BatchUpdateRequestV1,
                extra=(
                    (*asked, "The edits are taken, and the task actor still has to act on one or more of the tasks"),
                ),
                description="Edit many tasks, all or none",
            ),
        ),
        WriteRoute(
            "/v1/tasks/{id:path}",
            ("PATCH",),
            encoded(edit, keyed=False),
            op=Op(
                "Update task",
                BODIES["v1_task_written"],
                TaskPatchRequestV1,
                extra=((*asked, "The edit is taken, and the task actor still has to act on the task"),),
                description="Change the fields named of a task, over the etag read: edit, park, or ask for a freeze or unfreeze",
            ),
        ),
        ReadRoute(
            "/v1/tasks/{id}/rows",
            task_rows_read,
            frozenset(MachineTaskListRequestV1.model_fields),
            op=Op(
                "List task rows",
                BODIES["v1_task_rows"],
                deprecated=True,
                description="A page of a task's machine rows, each with every step the event log holds of it",
                takes=_ROW_FIELDS,
                rule=f"`taskId` takes an id, never a key. {_TEXT_RULE}",
                most=_MAX_SIZE,
            ),
        ),
        ReadRoute(
            "/v1/tasks/{id}/comments",
            task_comments_read,
            frozenset(CommentListRequestV1.model_fields),
            op=Op(
                "List task comments",
                BODIES["v1_task_comments"],
                description="A page of a task's comments, oldest first",
                takes=TAKES["comments"],
                most=MAX_COMMENTS,
            ),
        ),
        ReadRoute(
            "/v1/tasks/{id}/moves",
            moves,
            op=Op(
                "List task moves",
                BODIES["task_moves"],
                description="The verdict on each column a task may move to; `GET /api/v1/machines/{name}/transitions` "
                "replaces it",
                deprecated=True,
            ),
        ),
        ReadRoute(
            "/v1/tasks/-/spend",
            task_spend_records,
            frozenset(TaskSpendRecordListRequestV1.model_fields),
            op=Op(
                "List task spend records",
                BODIES["v1_task_spend_records"],
                deprecated=True,
                bare=Unimplemented,
                description="A page of what each finished task spent beside its norm; `GET /api/v1/spend` replaces it",
                takes=_TASK_SPEND_FIELDS,
                most={"BASIC": _MAX_SIZE, "FULL": _MAX_FULL_SPEND_RECORDS},
            ),
        ),
        ReadRoute(
            "/v1/tasks/{id}/spend",
            task_spend,
            op=Op(
                "Get task spend",
                BODIES["v1_task_spend"],
                deprecated=True,
                description="A task's spend record, with its phases; `GET /api/v1/spend` filtered by `taskId` replaces it",
            ),
        ),
        ReadRoute(
            "/v1/tasks/{id}/workspace",
            task_workspace_read,
            op=Op(
                "Get task workspace",
                BODIES["v1_task_workspace"],
                description="A task's workspace record, a removed one too; 404 for a task with none",
            ),
        ),
        ReadRoute(
            "/v1/tasks/{id}/record",
            task_record_read,
            op=Op(
                "Get task record",
                BODIES["v1_task_record"],
                description="What a task's open draws: its FULL view, rows, moves, milestone, linked docs and actor faults",
            ),
        ),
        ReadRoute(
            "/v1/stream",
            followed_stream,
            frozenset(StreamRequest.model_fields) - {"from_"} | {"from"},
            op=Op(
                "Get stream",
                BODIES["error"],
                required=("from",),
                extra=(
                    (
                        *event_stream,
                        "One `next` event for each health, `TaskChangeV1` past `from`, with `sessions=true`, session "
                        "state and, with `accounts=true`, `account` (each as it stands, then each whose `state`, "
                        "`downReason` or `downSince` changes); 410 `REREAD` when the position is no longer held",
                        StreamEventV1,
                    ),
                ),
                description="The health, Task changes, sessions and accounts a page follows, on one connection",
            ),
        ),
        ReadRoute(
            "/v1/spend",
            spend_list,
            frozenset(TaskSpendRecordListRequestV1.model_fields),
            op=Op(
                "List spend",
                BODIES["v1_task_spend_records"],
                bare=Unimplemented,
                description="A page of what each finished task spent beside its norm, every phase together, oldest finish "
                "first; or, filtered by `taskId`, what one task spent, open or finished",
                takes=_SPEND_FIELDS,
                rule="`taskId` takes a key or an id, and joins no other comparison.",
                most={"BASIC": _MAX_SIZE, "FULL": _MAX_FULL_SPEND_RECORDS},
            ),
        ),
        ReadRoute(
            "/v1/taskSpend",
            task_spend_list,
            frozenset(TaskSpendListRequestV1.model_fields),
            op=Op(
                "List task spend",
                BODIES["v1_task_spend_list"],
                deprecated=True,
                bare=Unimplemented,
                description="A page of the spend against the norm that completed tasks settled with in the last 30 days, a row per "
                "task with a norm",
                takes=_TASK_SPEND_FIELDS,
                most=_MAX_SIZE,
            ),
        ),
        ReadRoute(
            "/v1/actor/history",
            actor_history_read,
            frozenset(ActorHistoryRequestV1.model_fields),
            op=Op(
                "List actor history",
                BODIES["v1_actor_history"],
                description="A page of what the task actor did, newest first",
                takes=_ACTOR_HISTORY_FIELDS,
                rule=f"`taskId` takes a key or an id. {_TEXT_RULE}",
                most=_MAX_SIZE,
            ),
        ),
        ReadRoute(
            "/v1/actionRuns",
            action_run_list,
            frozenset(ActorHistoryRequestV1.model_fields),
            op=Op(
                "List action runs",
                BODIES["v1_action_runs"],
                deprecated=True,
                description="A page of the runs of policy actions, newest first; `GET /api/v1/actor/history` replaces it",
                takes=_ACTION_RUN_FIELDS,
                rule=f"`taskId` takes a key or an id. {_TEXT_RULE}",
                most=_MAX_SIZE,
            ),
        ),
        ReadRoute(
            "/v1/alertOwnerTasks",
            alert_owners.listed,
            frozenset(AlertOwnerTaskListRequestV1.model_fields),
            op=Op(
                "List alert owner tasks",
                BODIES["v1_alert_owner_tasks"],
                deprecated=True,
                description="The open tasks that answer an alert, a row per alert and task",
                most=alert_owners.MAX_SIZE,
            ),
        ),
        ReadRoute(
            "/v1/board",
            board_read,
            op=Op(
                "Get board",
                BODIES["v1_board"],
                description="The board's task prefix, state roles, phase machine and views",
            ),
        ),
        ReadRoute(
            "/v1/doctor",
            board.doctor,
            op=Op("Get doctor report", BODIES["doctor"], description="The contract report"),
        ),
        ReadRoute(
            "/v1/health",
            or_events(ready, board.health_changes),
            op=Op(
                "Get health",
                BODIES["ready"],
                extra=(
                    (
                        *event_stream,
                        "The readiness report; with `Accept: text/event-stream`: a `next` event holding a `Health` on connect, then one "
                        "each time the components, build or restarting change",
                    ),
                ),
                description="Whether the server is ready",
            ),
        ),
        ReadRoute(
            "/v1/accounts",
            accounts,
            op=Op(
                "List accounts",
                BODIES["v1_accounts"],
                description="The accounts in settings, each with its adapter, state and usage",
            ),
        ),
        WriteRoute(
            "/v1/accounts/{name}:reconnect",
            ("POST",),
            returned("v1_account", reconnect_account),
            op=Op(
                "Reconnect account",
                BODIES["v1_account"],
                query=("requestId",),
                description="Try an account's route again now",
            ),
        ),
        ReadRoute(
            "/v1/harnesses",
            harnesses,
            op=Op("Get harness settings", BODIES["v1_harnesses"], description="The harnesses and their windows"),
        ),
        WriteRoute(
            "/v1/harnesses",
            ("PATCH",),
            returned("v1_harnesses", change),
            op=Op(
                "Update harness settings",
                BODIES["v1_harnesses"],
                HarnessesRequestV1,
                description="Change the tiers and any harness, naming only the harnesses that change",
            ),
        ),
        ReadRoute(
            "/v1/sessions",
            session_read,
            frozenset({"pageSize", "pageToken", "filter", "stream"}),
            op=Op(
                "List sessions",
                BODIES["v1_sessions"],
                extra=(
                    (
                        *event_stream,
                        "With `stream=true`: one `next` event holding a session for each the filter keeps as it stands, then one "
                        "for each whose state or `stopsOn` changes, the change that takes it out of the filter included",
                    ),
                ),
                description="Harness sessions",
                takes=_SESSION_FIELDS,
                rule=f"`taskId` takes a key or an id, and `:` reads as `=` on it. {_TEXT_RULE}",
                most=_MAX_SIZE,
            ),
        ),
        WriteRoute(
            "/v1/sessions/{id}:report",
            ("POST",),
            recorded(sessions.report),
            op=Op(
                "Report session",
                request=SessionReportV1,
                status=("202",),
                description="Record what a session says of itself",
            ),
        ),
        WriteRoute(
            "/v1/sessions:hook",
            ("POST",),
            returned_then("v1_harness_hook", sessions.hook, keyed=False),
            op=Op(
                "Hook session",
                BODIES["v1_harness_hook"],
                "application/json",
                query=("harness",),
                required=("harness",),
                optional_headers=(
                    hook_rules.SESSION_HEADER,
                    hook_rules.INBOX_HEADER,
                    hook_rules.INBOX_TOKEN_HEADER,
                    hook_rules.ENTRYPOINT_HEADER,
                    hook_rules.CONFIG_DIR_HEADER,
                ),
                description="A harness posts one hook input, as the harness wrote it. "
                "A post carrying `X-Starpulse-Inbox-Token`, the token of the inbox socket "
                "`X-Starpulse-Inbox` names, registers that inbox as the session's, with the "
                "`CLAUDE_CODE_ENTRYPOINT` `X-Starpulse-Entrypoint` names, and records nothing else; "
                "`X-Starpulse-Config-Dir`, the `CLAUDE_CONFIG_DIR` the session runs under and empty for none, names its account. Any other "
                "post records opened, active or settled from the hook's event and session id. A post of a Cursor tool "
                "call (`preToolUse`, `postToolUse` or `postToolUseFailure`) reports nothing: it notes the call on the "
                "task of the session, else of the one `X-Starpulse-Session` names, and nothing where neither holds one. The answer to "
                "a Cursor `postToolUse` or `stop` carries the messages waiting for the session, as `additional_context` or "
                "`followup_message`, which are marked delivered once it is sent. For a hook that "
                "runs before a `board_take` call, the answer holds the tool input with the calling session and harness "
                "added, unless `X-Starpulse-Session` names the session a launch already named. A body the server cannot read is counted and answered 200. A post reporting a session StarPulse "
                "does not know is counted and answered 404, and opens none.",
            ),
        ),
        WriteRoute(
            "/v1/sessions/{id}:collect",
            ("POST",),
            returned_then("v1_session_messages", sessions.collect),
            op=Op(
                "Collect session",
                BODIES["v1_session_messages"],
                query=("requestId",),
                description="Collect the messages waiting for a session, oldest first, which marks them delivered. "
                "At most 100 a call: call again until none is left. A call whose answer was lost is sent "
                "again with its `requestId`, which answers the same messages.",
            ),
        ),
        WriteRoute(
            "/v1/accounts/{name}:reportUsage",
            ("POST",),
            recorded(sessions.report_usage),
            op=Op(
                "Report account usage",
                request="application/json",
                status=("202",),
                description="An account's status line posts the usage the harness handed it. The body is the JSON a "
                "harness hands its status line, as it wrote it; for Claude Code its `rate_limits` windows. A reader of "
                "a harness's pools posts them as `pools`, by name. Every account that names the same usage meter shows "
                "this usage.",
            ),
        ),
        ReadRoute(
            "/v1/scheduler",
            or_events(scheduler_status, partial(scheduler.changes, kind="v1_scheduler_change")),
            frozenset({"from"}),
            op=Op(
                "Get scheduler",
                BODIES["v1_scheduler"],
                bare=NoScheduler,
                extra=(
                    (
                        *event_stream,
                        "The status as JSON; with `Accept: text/event-stream` and `from`: one `next` event holding a "
                        "`SchedulerChange` for each status published after that position",
                    ),
                ),
                description="The scheduler's status at a stream position",
            ),
        ),
    ]
