"""The records of `/api/v1`, each list paged by `pageSize` and `pageToken` and narrowed by `filter`, each read in the
`BASIC` or `FULL` view, and the writes of docs, milestones, machines and policies, each answering the record as a read
then returns it.

- `POST` on `/api/v1/machines` or `/api/v1/policies` creates one (201); `PATCH` on one writes the fields named over its
  `etag`, which a policy edit may leave out; `DELETE` archives it and `POST :undelete` restores its last version.
- A `DELETE` of any of the four records may send a `reason`, which its reads return as `archiveReason` until it is
  restored; a blank one is none.

- `GET /api/v1/docs`, `/api/v1/milestones`, `/api/v1/machines` and `/api/v1/policies`, and one record of each by id or
  name under it.
- `POST /api/v1/docs` and `/api/v1/milestones` create one (201); `PATCH` on one writes the fields named over its `etag`,
  `DELETE` archives it and `POST :undelete` restores it. Each answers the record's `BASIC` view.
- `GET /api/v1/machines/{name}/history`: a page of what happened in a machine, newest first, `-` in every machine.
- `GET /api/v1/machineStateCounts`: how many things are in each state of each machine but the Board.
- `GET /api/v1/machines/{name}/rows` and `/api/v1/machineRowCounts`: deprecated for those two.
- `POST /api/v1/machines/{name}:transition` moves a thing of a machine, and `GET /api/v1/machines/{name}/transitions`
  lists the moves it may make now, judged for the caller the writer header names.
- `GET /api/v1/jobs` and `/api/v1/jobs/{name}`; with `Accept: text/event-stream` and `from`, each change past that position.
"""

from collections.abc import Callable, Mapping
from functools import partial
from typing import TYPE_CHECKING, Any, NamedTuple, get_args

from pydantic import BaseModel
from pydantic_core import to_json
from starlette.requests import Request
from starlette.responses import Response

from starpulse.contracts.api.declared import BODIES, Op
from starpulse.contracts.api.dto.errors import NoMachineStore, NoPolicyStore, NotHere, Unimplemented
from starpulse.contracts.api.dto.machine_definition import MachineRecord
from starpulse.contracts.api.dto.pages import MachineRow
from starpulse.contracts.api.dto.results import Accepted
from starpulse.contracts.api.dto.v1.lists import TaskKindListV1, TaskKindListWriteV1
from starpulse.contracts.api.dto.v1.records import (
    DocCreateRequestV1,
    DocPatchRequestV1,
    DocSummaryV1,
    DocsV1,
    HistoryRequestV1,
    JobItemV1,
    JobsChangeV1,
    JobsStreamRequestV1,
    JobsV1,
    MachineHistoryV1,
    MachinePatchV1,
    MachineRowCountsV1,
    MachineStateCountsV1,
    MilestoneCreateRequestV1,
    MilestonePatchRequestV1,
    MilestoneV1,
    PoliciesV1,
    PolicyCreateV1,
    PolicyPatchV1,
    PolicyV1,
    RecordRequestV1,
    RecordsRequestV1,
    RoleListV1,
    RoleListWriteV1,
    RowCountsRequestV1,
    RowsRequestV1,
    TaskTypeListV1,
    TaskTypeListWriteV1,
)
from starpulse.contracts.api.dto.v1.shared import InvalidView
from starpulse.contracts.api.dto.v1.tasks import View
from starpulse.contracts.api.dto.v1.transitions import (
    AllowedTransitionsV1,
    TransitionRequestV1,
    TransitionsRequestV1,
    TransitionV1,
)
from starpulse.contracts.requests.writer import HEADER as WRITER_HEADER
from starpulse.views.adapters.inbound.api.answering import answers, query, seams
from starpulse.views.adapters.inbound.api.machines import held_drawing, held_record, held_records, unchanged_record
from starpulse.views.adapters.inbound.api.streams import or_events
from starpulse.views.adapters.inbound.api.table import ApiRoute, ReadRoute, WriteRoute
from starpulse.views.adapters.inbound.api.tasks import onto_of, stream_position
from starpulse.views.adapters.inbound.api.writing import encoded, model_body, returned
from starpulse.views.adapters.inbound.compression import Encoded
from starpulse.views.application.commands.docs import create_doc_v1, delete_doc, edit_doc_v1, restore_doc
from starpulse.views.application.commands.guard import checked_query
from starpulse.views.application.commands.machines import (
    apply_roles,
    create_machine,
    delete_machine,
    edit_machine,
    read_roles,
    restore_machine,
)
from starpulse.views.application.commands.milestones import (
    create_milestone,
    delete_milestone,
    edit_milestone_v1,
    restore_milestone,
)
from starpulse.views.application.commands.policies import (
    archive_policy,
    create_policy,
    edit_policy,
    restore_policy,
)
from starpulse.views.application.commands.task_lists import apply_kinds, apply_types, read_kinds, read_types
from starpulse.views.application.commands.transitions import Kinds, allowed_transitions, transition
from starpulse.views.application.queries import record_reads_v1 as records
from starpulse.views.application.queries import runtime_reads_v1 as runtime
from starpulse.views.application.queries.list_filter import RULES, TAKES
from starpulse.views.application.queries.machine_history import MAX_ENTRIES, list_history
from starpulse.views.application.queries.page_tokens import NUMBERED, following_of
from starpulse.views.model.encoding import encode

if TYPE_CHECKING:  # annotation only
    from starpulse.board import NativeBoard
    from starpulse.runs.ports.jobs import StoredJobs
    from starpulse.views.adapters.inbound.api.routing import Api

#: The most moves a page of a thing's list holds.
MAX_TRANSITIONS = 500


def viewed(request: Request) -> dict[str, list[str]]:
    """The request's query; raises a 400 for a `view` that is none, where a query's other faults are 422s."""
    asked = query(request)
    if (view := asked.get("view", ["BASIC"])[-1]) not in get_args(View):
        raise InvalidView(view=view).refused()
    return asked


def _listed(request: Request) -> RecordsRequestV1:
    return checked_query(RecordsRequestV1, viewed(request))


def _view(request: Request) -> View:
    return checked_query(RecordRequestV1, viewed(request)).view


def _held(read: Callable[[str], Mapping[str, Any] | None], noun: str, ref: str) -> Mapping[str, Any]:
    if (record := read(ref)) is None:
        raise NotHere(noun=noun, ref=ref).refused()
    return record


@answers("v1_docs")
def doc_list(request: Request) -> DocsV1:
    return records.list_docs(_listed(request), seams(request).board)


@answers("v1_doc")
def doc_read(request: Request) -> DocSummaryV1:
    view, ref = _view(request), request.path_params["id"]
    return records.doc_view(_held(seams(request).board.read_doc, "doc", ref), view)


@answers("v1_milestones")
def milestone_list(request: Request) -> Encoded:
    page = encode("v1_milestones", records.list_milestones(_listed(request), seams(request).board))
    # at the fast level, not the middleware's 6: every milestone is one page the web reads whole
    return Encoded.if_accepted(page, request.headers.get("accept-encoding"))


@answers("v1_milestone")
def milestone_read(request: Request) -> MilestoneV1:
    _view(request)  # both views hold the same
    return records.milestone_view(_held(seams(request).board.read_milestone, "milestone", request.path_params["id"]))


@answers("v1_machines")
def machine_list(request: Request) -> Encoded:
    api = seams(request)
    asked = _listed(request)
    services = api.services
    machines, names, token, total = records.machines_listed(asked, services.machines, api.feed, services.documents)
    if asked.view == "BASIC":
        found = [encode("v1_machine", machines.row(name)) for name in names]
    else:
        held = held_records(api, {name: machines.held[name] for name in names if name not in machines.retired})
        found = [held.get(name) or encode("v1_machine", machines.retired_record(name)) for name in names]
    body = b'{"machines":[%s],"nextPageToken":%s,"totalSize":%d}'
    return Encoded(body % (b",".join(found), to_json(token), total), None)


@answers("v1_machine")
def machine_read(request: Request) -> Encoded:
    api = seams(request)
    view, name = _view(request), request.path_params["name"]
    if view == "FULL" and (kept := unchanged_record(api, name)):
        return kept  # before `Machines`, which loads every definition
    machines = records.Machines(api.services.machines, api.feed, api.services.documents, retired=True)
    if name not in machines.held and name not in machines.retired:
        raise NotHere(noun="machine", ref=name).refused()
    if view == "FULL" and name in machines.held:
        return held_record(api, name)  # built again only when what it is built from changed
    found = machines.row(name) if view == "BASIC" else machines.retired_record(name)
    return Encoded(encode("v1_machine", found), None)


@answers("v1_machine_drawing")
def machine_drawing_read(request: Request) -> Encoded:
    return held_drawing(seams(request), request.path_params["name"])


@answers("v1_machine_history")
def machine_history(request: Request) -> MachineHistoryV1:
    api = seams(request)
    asked = checked_query(HistoryRequestV1, query(request))
    return list_history(asked, request.path_params["name"], api.feed, lambda: stream_position(api))


def _counted(request: Request) -> MachineRowCountsV1:
    api = seams(request)
    asked = checked_query(RowCountsRequestV1, query(request))
    return runtime.row_counts(asked, api.feed, partial(stream_position, api))


@answers("v1_machine_state_counts")
def machine_state_counts(request: Request) -> MachineStateCountsV1:
    return MachineStateCountsV1.model_validate(_counted(request).model_dump())


@answers("v1_machine_rows")
def machine_rows(request: Request) -> Encoded:
    api = seams(request)
    asked = checked_query(RowsRequestV1, query(request))
    position = partial(stream_position, api)
    return Encoded(runtime.list_rows(asked, request.path_params["name"], api.feed, position), None)


@answers("v1_machine_row_counts")
def machine_row_counts(request: Request) -> MachineRowCountsV1:
    return _counted(request)


@answers("v1_policies")
def policy_list(request: Request) -> PoliciesV1:
    api = seams(request)
    return records.list_policies(_listed(request), api.services.policy_registry)


@answers("v1_policy")
def policy_read(request: Request) -> PolicyV1:
    _view(request)  # both views hold the same
    api = seams(request)
    return records.one_policy(request.path_params["name"], api.services.policy_registry)


@answers("v1_roles")
def role_list(request: Request) -> RoleListV1:
    return read_roles(seams(request).services.machines)


def _role_routes(api: Api) -> list[ApiRoute]:
    store = api.services.machines

    def patched(request: Request) -> object:
        return apply_roles(model_body(request, RoleListWriteV1), store)

    answered = BODIES["v1_roles"]
    return [
        ReadRoute(
            "/v1/roles",
            role_list,
            op=Op("List roles", answered, bare=NoMachineStore, description="The owner's role list and its version"),
        ),
        WriteRoute(
            "/v1/roles",
            ("PATCH",),
            returned("v1_roles", patched),
            op=Op("Update role list", answered, RoleListWriteV1, description="Apply the owner's role list whole"),
        ),
    ]


@answers("v1_task_kinds")
def kind_list(request: Request) -> TaskKindListV1:
    api = seams(request)
    return read_kinds(api.services.policy_registry, api.feed.time_budgets)


@answers("v1_task_types")
def type_list(request: Request) -> TaskTypeListV1:
    return read_types(seams(request).services.policy_registry)


def _list_routes(api: Api) -> list[ApiRoute]:
    """The owner's kinds and types, each read and applied whole."""
    services = api.services

    def kinds(request: Request) -> object:
        body = model_body(request, TaskKindListWriteV1)
        feed, registry = api.feed, services.policy_registry
        return apply_kinds(body, services.documents, services.machines, feed.phase_machine, registry, feed.time_budgets)

    def types(request: Request) -> object:
        return apply_types(model_body(request, TaskTypeListWriteV1), services.policy_registry)

    return [
        ReadRoute(
            "/v1/taskKinds",
            kind_list,
            op=Op(
                "List task kinds",
                BODIES["v1_task_kinds"],
                bare=NoPolicyStore,
                description="The owner's task kinds, each with its path and time budgets",
            ),
        ),
        WriteRoute(
            "/v1/taskKinds",
            ("PATCH",),
            returned("v1_task_kinds", kinds),
            op=Op(
                "Update task kind list",
                BODIES["v1_task_kinds"],
                TaskKindListWriteV1,
                description="Apply the owner's task kinds whole",
            ),
        ),
        ReadRoute(
            "/v1/taskTypes",
            type_list,
            op=Op("List task types", BODIES["v1_task_types"], bare=NoPolicyStore, description="The owner's task types"),
        ),
        WriteRoute(
            "/v1/taskTypes",
            ("PATCH",),
            returned("v1_task_types", types),
            op=Op(
                "Update task type list",
                BODIES["v1_task_types"],
                TaskTypeListWriteV1,
                description="Apply the owner's task types whole",
            ),
        ),
    ]


def _jobs(api: Api) -> StoredJobs:
    if (jobs := api.services.jobs) is None:
        raise Unimplemented(error="this server reads no runs").refused()
    return jobs


@answers("v1_jobs")
def job_list(request: Request) -> JobsV1:
    api = seams(request)
    return runtime.list_jobs(_listed(request), api.feed, _jobs(api), api.snapshots.position)


def job_changes(request: Request) -> Response:
    api = seams(request)
    asked = checked_query(JobsStreamRequestV1, query(request))

    def change(at: int, name: str, data: dict) -> bytes | None:
        found = runtime.jobs_change(at, name, data)
        return None if found is None else encode("v1_jobs_change", found)

    return api.streams.summary_changes(request, asked.from_, change)


@answers("v1_job")
def job_read(request: Request) -> JobItemV1:
    api = seams(request)
    return runtime.one_job(request.path_params["name"], _view(request), api.feed, _jobs(api))


def _reason(request: Request) -> str | None:
    """The archive reason a DELETE sends, None for none or a blank one."""
    return request.query_params.get("reason", "").strip() or None


def _machine_row(api: Api, name: str) -> MachineRow:
    """The `BASIC` view of the machine `name` as a read now returns it: what each of its writes answers."""
    services = api.services
    return records.Machines(services.machines, api.feed, services.documents, retired=True).row(name)


def kinds_of(api: Api) -> Kinds:
    registry = api.services.policy_registry
    return (lambda: registry.lists.kinds()[0]) if registry else tuple


@answers("v1_machine_transitions")
def machine_transitions(request: Request) -> AllowedTransitionsV1:
    """A page of the moves; its token holds only while the thing stays where it was."""
    api, asked = seams(request), checked_query(TransitionsRequestV1, query(request))
    writer = request.headers.get(WRITER_HEADER, "").strip()
    at, moves = allowed_transitions(asked.key, request.path_params["name"], writer, api.feed, kinds_of(api))
    placed = [((place, move.event), move) for place, move in enumerate(moves)]
    size = records.size_of(MAX_TRANSITIONS, asked.pageSize)
    page, token = following_of(placed, size, asked.pageToken, at, NUMBERED)
    return AllowedTransitionsV1(transitions=page, nextPageToken=token, totalSize=len(placed))


def _transition_route(api: Api) -> WriteRoute:
    onto, kinds = onto_of(api), kinds_of(api)

    def moved(request: Request) -> TransitionV1:
        body, writer = model_body(request, TransitionRequestV1), request.headers.get(WRITER_HEADER, "").strip()
        name, record = request.path_params["name"], api.services.record_move
        return transition(body, name, writer, onto, record=record, kinds=kinds, clock=api.clock)

    return WriteRoute(
        "/v1/machines/{name}:transition",
        ("POST",),
        encoded(moved, read=lambda made: (200 if made.occurredOn else 202, encode("v1_machine_transition", made))),
        op=Op(
            "Transition task or run",
            BODIES["v1_machine_transition"],
            TransitionRequestV1,
            status=("200", "202"),
            writer=True,
            description="Send a task or run one event of a machine: 200 with the move, or 202 when the task actor "
            "still has to make it",
        ),
    )


def _machine_writes(api: Api) -> list[ApiRoute]:
    store, documents = api.services.machines, api.services.documents
    registry, report = api.services.policy_registry, api.services.report_overlaps

    def created(request: Request) -> object:
        body = model_body(request, MachineRecord)
        create_machine(body, documents, store, registry, report)
        return body.name

    def patched(request: Request) -> object:
        name = request.path_params["name"]
        edit_machine(model_body(request, MachinePatchV1), name, documents, store, registry, report)
        return name

    def archived(request: Request) -> object:
        name = request.path_params["name"]
        delete_machine(name, store, _reason(request))
        return name

    def undeleted(request: Request) -> object:
        name = request.path_params["name"]
        restore_machine(name, store)
        return name

    row = partial(_machine_row, api)

    written = BODIES["v1_machine_written"]
    return [
        _transition_route(api),
        WriteRoute(
            "/v1/machines",
            ("POST",),
            returned("v1_machine_written", created, 201, read=row),
            op=Op("Create machine", written, MachineRecord, query=("requestId",), status=("201",), writer=True),
        ),
        WriteRoute(
            "/v1/machines/{name}:undelete",
            ("POST",),
            returned("v1_machine_written", undeleted, read=row),
            op=Op(
                "Undelete machine",
                written,
                query=("requestId",),
                writer=True,
                description="Restore an archived machine's last version",
            ),
        ),
        WriteRoute(
            "/v1/machines/{name}",
            ("PATCH",),
            returned("v1_machine_written", patched, read=row),
            op=Op(
                "Update machine",
                written,
                MachinePatchV1,
                writer=True,
                description="Change the fields named of a machine, over the etag read",
            ),
        ),
        WriteRoute(
            "/v1/machines/{name}",
            ("DELETE",),
            returned("v1_machine_written", archived, read=row),
            op=Op(
                "Delete machine",
                written,
                query=("reason", "requestId"),
                writer=True,
                description="Archive a machine, keeping every version",
            ),
        ),
    ]


def _policy_writes(api: Api) -> list[ApiRoute]:
    services = api.services
    registry = services.policy_registry
    reads = (services.documents, services.machines, registry, services.shipped_machines, services.report_overlaps)

    def written(name: str) -> PolicyV1:
        return records.one_policy(name, registry)

    def created(request: Request) -> str:
        return create_policy(model_body(request, PolicyCreateV1), *reads)

    def patched(request: Request) -> str:
        return edit_policy(model_body(request, PolicyPatchV1), request.path_params["name"], *reads)

    def archived(request: Request) -> str:
        return archive_policy(request.path_params["name"], registry, _reason(request))

    def undeleted(request: Request) -> str:
        return restore_policy(request.path_params["name"], *reads)

    answered = BODIES["v1_policy"]
    return [
        WriteRoute(
            "/v1/policies",
            ("POST",),
            returned("v1_policy", created, 201, read=written),
            op=Op("Create policy", answered, PolicyCreateV1, status=("201",), writer=True),
        ),
        WriteRoute(
            "/v1/policies/{name}:undelete",
            ("POST",),
            returned("v1_policy", undeleted, read=written),
            op=Op(
                "Undelete policy",
                answered,
                query=("requestId",),
                writer=True,
                description="Restore an archived policy's last version",
            ),
        ),
        WriteRoute(
            "/v1/policies/{name}",
            ("PATCH",),
            returned("v1_policy", patched, read=written),
            op=Op(
                "Update policy",
                answered,
                PolicyPatchV1,
                writer=True,
                description="Change the fields named of a policy",
            ),
        ),
        WriteRoute(
            "/v1/policies/{name}",
            ("DELETE",),
            returned("v1_policy", archived, read=written),
            op=Op(
                "Delete policy",
                answered,
                query=("reason", "requestId"),
                writer=True,
                description="Archive a policy, keeping every version",
            ),
        ),
    ]


class _Writes(NamedTuple):
    """What one resource's create, edit, archive and restore routes take and do."""

    noun: str
    create_body: type[BaseModel]
    patch_body: type[BaseModel]
    create: Callable[[Any, NativeBoard], Accepted]
    edit: Callable[[Any, str, NativeBoard], Accepted]
    archive: Callable[[str, NativeBoard, str | None], Accepted]
    restore: Callable[[str, NativeBoard], Accepted]
    answered: Callable[[NativeBoard, str], BaseModel]


def _doc_answered(board: NativeBoard, ref: str) -> DocSummaryV1:
    return records.doc_view(_held(board.read_doc, "doc", ref), "BASIC")


def _milestone_answered(board: NativeBoard, ref: str) -> MilestoneV1:
    return records.milestone_view(_held(board.read_milestone, "milestone", ref))


_DOCS = _Writes(
    "doc",
    DocCreateRequestV1,
    DocPatchRequestV1,
    create_doc_v1,
    edit_doc_v1,
    delete_doc,
    restore_doc,
    _doc_answered,
)
_MILESTONES = _Writes(
    "milestone",
    MilestoneCreateRequestV1,
    MilestonePatchRequestV1,
    create_milestone,
    edit_milestone_v1,
    delete_milestone,
    restore_milestone,
    _milestone_answered,
)


def _record_writes(board: NativeBoard, one: str, kind: str, writes: _Writes) -> list[ApiRoute]:
    """The create, edit, archive and restore routes of the resource at `one`, each answering its record as a `kind`."""

    def answered(written: Accepted) -> BaseModel:
        return writes.answered(board, str(written.key))

    def created(request: Request) -> Accepted:
        return writes.create(model_body(request, writes.create_body), board)

    def edited(request: Request) -> Accepted:
        sent = model_body(request, writes.patch_body)
        return writes.edit(sent, request.path_params["id"], board)

    def archived(request: Request) -> Accepted:
        return writes.archive(request.path_params["id"], board, _reason(request))

    def restored(request: Request) -> Accepted:
        return writes.restore(request.path_params["id"], board)

    noun, body = writes.noun, BODIES[kind]
    return [
        WriteRoute(
            one.rpartition("/")[0],
            ("POST",),
            returned(kind, created, 201, read=answered),
            op=Op(f"Create {noun}", body, writes.create_body, status=("201",), writer=True),
        ),
        WriteRoute(
            f"{one}:undelete",
            ("POST",),
            returned(kind, restored, read=answered),
            op=Op(
                f"Undelete {noun}",
                body,
                query=("requestId",),
                writer=True,
                description=f"Restore an archived {noun}",
            ),
        ),
        WriteRoute(
            one,
            ("PATCH",),
            returned(kind, edited, read=answered),
            op=Op(
                f"Update {noun}",
                body,
                writes.patch_body,
                writer=True,
                description=f"Write the fields of a {noun} over its etag",
            ),
        ),
        WriteRoute(
            one,
            ("DELETE",),
            returned(kind, archived, read=answered),
            op=Op(
                f"Delete {noun}",
                body,
                query=("reason", "requestId"),
                writer=True,
                description=f"Archive a {noun}",
            ),
        ),
    ]


def _list(path: str, endpoint, kind: str, summary: str, description: str, extra: tuple = ()) -> ReadRoute:
    params = frozenset(RecordsRequestV1.model_fields) | ({"from"} if extra else frozenset())
    resource = path.rsplit("/", 1)[-1]
    op = Op(
        summary,
        BODIES[kind],
        extra=extra,
        description=description,
        takes=TAKES[resource],
        rule=RULES.get(resource, ""),
        most=runtime.MAX_JOBS if resource == "jobs" else records.MAX_SIZE[resource],
    )
    return ReadRoute(path, endpoint, params, op=op)


def _record(path: str, endpoint, kind: str, summary: str, description: str) -> ReadRoute:
    return ReadRoute(
        path, endpoint, frozenset(RecordRequestV1.model_fields), op=Op(summary, BODIES[kind], description=description)
    )


def routes(api: Api) -> list[ApiRoute]:
    writes = [
        *_record_writes(api.board, "/v1/docs/{id:path}", "v1_doc_written", _DOCS),
        *_record_writes(api.board, "/v1/milestones/{id}", "v1_milestone", _MILESTONES),
    ]
    stream = (
        "200",
        "text/event-stream",
        "The page as JSON; with `Accept: text/event-stream` and `from`: one `next` event holding a `JobsChangeV1` for "
        "each change of the jobs past that position. `pageSize`, `pageToken` and `view` are not read",
        JobsChangeV1,
    )
    return [
        *_machine_writes(api),  # first: `{name}:undelete` would else read as a `{name}`
        *_policy_writes(api),
        *_role_routes(api),
        *_list_routes(api),
        *writes,
        _list(
            "/v1/docs",
            doc_list,
            "v1_docs",
            "List docs",
            "A page of the docs a filter keeps",
        ),
        _record("/v1/docs/{id:path}", doc_read, "v1_doc", "Get doc", "A doc by its id or key, an archived one's too"),
        _list(
            "/v1/milestones",
            milestone_list,
            "v1_milestones",
            "List milestones",
            "A page of the milestones a filter keeps",
        ),
        _record("/v1/milestones/{id}", milestone_read, "v1_milestone", "Get milestone", "A milestone by its id or key"),
        _list(
            "/v1/machines",
            machine_list,
            "v1_machines",
            "List machines",
            "A page of the machines a filter keeps",
        ),
        _record(
            "/v1/machines/{name}",
            machine_read,
            "v1_machine",
            "Get machine",
            "A machine by its name, a retired one too",
        ),
        ReadRoute(
            "/v1/machines/{name}/drawing",
            machine_drawing_read,
            op=Op(
                "Get machine drawing",
                BODIES["v1_machine_drawing"],
                description="Where the page places a machine, by its name, a retired one too",
                singleton=True,
            ),
        ),
        ReadRoute(
            "/v1/machines/{name}/history",
            machine_history,
            frozenset(HistoryRequestV1.model_fields),
            op=Op(
                "List machine history",
                BODIES["v1_machine_history"],
                description="A page of what happened in one machine, or with `-` in every one, newest first",
                takes=TAKES["history"],
                rule=RULES["history"],
                most=MAX_ENTRIES,
            ),
        ),
        ReadRoute(
            "/v1/machineStateCounts",
            machine_state_counts,
            frozenset(RowCountsRequestV1.model_fields),
            op=Op(
                "List machine state counts",
                BODIES["v1_machine_state_counts"],
                description="A page of how many things are in each state of each machine but the Board",
                most=runtime.MAX_ROWS,
            ),
        ),
        ReadRoute(
            "/v1/machines/{name}/rows",
            machine_rows,
            frozenset(RowsRequestV1.model_fields),
            op=Op(
                "List machine rows",
                BODIES["v1_machine_rows"],
                deprecated=True,
                description="A page of the rows one machine holds, or with `-` every one but the Board's, none with a trail",
                takes=TAKES["rows"],
                rule=RULES["rows"],
                most=runtime.MAX_ROWS,
            ),
        ),
        ReadRoute(
            "/v1/machines/{name}/transitions",
            machine_transitions,
            frozenset(TransitionsRequestV1.model_fields),
            op=Op(
                "List machine transitions",
                BODIES["v1_machine_transitions"],
                required=("key",),
                writer=True,
                most=MAX_TRANSITIONS,
                description="The moves a task or run may make now in a machine, each judged for the caller",
            ),
        ),
        ReadRoute(
            "/v1/machineRowCounts",
            machine_row_counts,
            frozenset(RowCountsRequestV1.model_fields),
            op=Op(
                "List machine row counts",
                BODIES["v1_machine_row_counts"],
                deprecated=True,
                description="A page of how many rows sit in each state of each machine but the Board's",
                most=runtime.MAX_ROWS,
            ),
        ),
        _list("/v1/policies", policy_list, "v1_policies", "List policies", "A page of the policies a filter keeps"),
        _record(
            "/v1/policies/{name}",
            policy_read,
            "v1_policy",
            "Get policy",
            "A policy by its name or id, an archived one too",
        ),
        _record("/v1/jobs/{name:path}", job_read, "v1_job", "Get job", "One job by its name"),
        _list("/v1/jobs", or_events(job_list, job_changes), "v1_jobs", "List jobs", "A page of the jobs", (stream,)),
    ]
