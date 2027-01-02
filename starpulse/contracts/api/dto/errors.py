# Each class narrows `code` to its own literal, which OpenAPI tells a status's causes apart by.
# ty: ignore[incompatible-attribute-override, incompatible-mutable-override]
"""The bodies a route answers with when it refuses: one class per status, and under it one per cause. A cause states
its `code` and typed fields, and renders `error` from them; nothing parses `error`. The base and the body a request
model refuses are `contracts.requests.refusals`, which every tier reads."""

from typing import Any, ClassVar, Literal

from pydantic import Field
from pydantic.json_schema import SkipJsonSchema

from starpulse.contracts.api._base import _Api
from starpulse.contracts.requests.refusals import ApiError, InvalidBody, Refusal, Unprocessable
from starpulse.contracts.requests.refusals import FieldFault as FieldFault
from starpulse.contracts.values.store_values import Deed
from starpulse.contracts.values.task_values import ProofKind

_ADMIN_USAGE = (
    'admin takes any of {"autopilot": true|false, "harness": "<name>", "fullAccounts": true|false, '
    '"quietHours": {"start", "end", "timezone"}|null, '
    '"sessionCap": <whole number above zero>|null, "cpuLimit": <percent above 0, at most 100>|null, '
    '"memoryLimit": <percent above 0, at most 100>|null, "theme": {"pack", "background", "imported"}, '
    '"prefs": {"scale", "motion", "opensOn", "density", "clock"}, '
    '"board": {"starmap"|"kanban": {"keep": "midnight"|"hours"|"off", "hours": <1 to 720>}}}; pauses are the scheduler\'s to set, '
    "and timezone is `[board] timezone` of starpulse.toml"
)
_HARNESSES_USAGE = 'harnesses takes {"tiers": [<name>, ...]} and/or {"selected": <harness name>} and/or {"harnesses": [<harness as GET answers it>, ...]}'


class SkillRefusal(ApiError):
    """A refusal a skill satisfies: the skill that produces what the guard needs."""

    skill: str
    #: The key of the board rule the write broke, "" when no rule refused it; no response carries it.
    rule: SkipJsonSchema[str] = Field("", exclude=True)


class BadRequest(ApiError):
    """A 400: a request the server cannot act on."""

    status: ClassVar[int] = 400
    code: Literal["bad_request"] = "bad_request"


class SkillBadRequest(SkillRefusal, BadRequest):
    """A 400 a skill satisfies."""

    code: Literal["skill_needed"] = "skill_needed"


class MissingReason(BadRequest):
    """A park on the operator with no ask."""

    code: Literal["missing_reason"] = "missing_reason"

    def _message(self) -> str:
        return "operator needs the ask, which only the operator can answer"


class NoHarness(BadRequest):
    """A start naming no harness."""

    code: Literal["no_harness"] = "no_harness"

    def _message(self) -> str:
        return "harness must be a non-empty name from agent-harnesses.toml"


class UnknownStartMode(BadRequest):
    """A start in a mode no session runs in."""

    code: Literal["unknown_start_mode"] = "unknown_start_mode"

    def _message(self) -> str:
        return 'mode must be "interactive" or "headless"'


class ReasonWithoutDone(BadRequest):
    """A reason sent with a move to another lane than Done."""

    code: Literal["reason_without_done"] = "reason_without_done"

    def _message(self) -> str:
        return "a reason goes only with a move to Done"


class NotEditable(BadRequest):
    """An edit of a field the task does not hold."""

    code: Literal["not_editable"] = "not_editable"
    task: str
    field: str

    def _message(self) -> str:
        return f"{self.field} is not an editable field of {self.task}"


class NoEtag(BadRequest):
    """A `/api/v1` edit of a field that does not send back the `etag` it read."""

    code: Literal["no_etag"] = "no_etag"
    field: str

    def _message(self) -> str:
        return f"the edit of {self.field} sends no etag"


class EmptyPatch(BadRequest):
    """A patch with no change and no comment."""

    code: Literal["empty_patch"] = "empty_patch"

    def _message(self) -> str:
        return 'a patch needs {"etag": "...", "changes": {...}} or a "comment"'


class ReopenWithOthers(BadRequest):
    """A reopen that changes more than a reopen may."""

    code: Literal["reopen_with_others"] = "reopen_with_others"

    def _message(self) -> str:
        return "a reopen changes only `status`, and `archived` when it was archived"


class TitleMissing(BadRequest):
    """An add with no title."""

    code: Literal["title_missing"] = "title_missing"

    def _message(self) -> str:
        return 'an add needs {"title": "<text>"}'


class NoIncidentSession(BadRequest):
    """An incident open that names no finder session."""

    code: Literal["no_incident_session"] = "no_incident_session"

    def _message(self) -> str:
        return "an incident open names the finder's `session`"


class IncidentCitesNothing(BadRequest):
    """An incident open lacking the `kind` of ref its `incident` type requires."""

    code: Literal["incident_cites_nothing"] = "incident_cites_nothing"
    incident: str
    kind: str

    def _message(self) -> str:
        return (
            f"incident {self.incident} cites no `{self.kind}` ref: "
            f"`[bridge.topics.{self.incident}]` requires one in `cites`"
        )


class IncidentTopicUndeclared(BadRequest):
    """An incident open on a topic the served config declares no `[bridge.topics.<topic>]` table for."""

    code: Literal["incident_topic_undeclared"] = "incident_topic_undeclared"
    topic: str
    declared: list[str]

    def _message(self) -> str:
        return f"incident topic {self.topic} is not declared: post to one of {self.declared}"


class InvalidSetting(BadRequest):
    """A setting its owner refuses, worded by the owner."""

    code: Literal["invalid_setting"] = "invalid_setting"


class AdminUsage(BadRequest):
    """An admin write naming no settings, or one with no value."""

    code: Literal["admin_usage"] = "admin_usage"

    def _message(self) -> str:
        return _ADMIN_USAGE


class HarnessesUsage(BadRequest):
    """A harnesses write naming none of its fields."""

    code: Literal["harnesses_usage"] = "harnesses_usage"

    def _message(self) -> str:
        return _HARNESSES_USAGE


class SelectedCannotStart(BadRequest):
    """A selected harness that cannot start sessions."""

    code: Literal["selected_cannot_start"] = "selected_cannot_start"
    chosen: str

    def _message(self) -> str:
        return f"the selected harness must be one that can start sessions, not {self.chosen!r}"


class Unauthorized(ApiError):
    """A 401: a push whose bearer token is missing or wrong."""

    status: ClassVar[int] = 401
    code: Literal["unauthorized"] = "unauthorized"


class BadAgentKey(Unauthorized):
    """A request whose `X-StarPulse-Agent-Key` this server did not sign."""

    code: Literal["bad_agent_key"] = "bad_agent_key"

    def _message(self) -> str:
        return "The session's agent key is not one this server signed"


class Forbidden(ApiError):
    """A 403: a write from a source that may not write, or another web page."""

    status: ClassVar[int] = 403
    code: Literal["forbidden"] = "forbidden"


class MoveRequestRefused(Forbidden):
    """A session asking for a move it may not request."""

    code: Literal["move_request_refused"] = "move_request_refused"

    def _message(self) -> str:
        return (
            "a session asks only to cut a Planned task, resume a Needs attention one, reopen a Done one or hand a Waiting "
            "one back to Ready, each by `board_move` (`POST /api/v1/machines/board:transition`); to park a task on another "
            "task, send `dependencies` alone, with no `etag`, and the task actor moves it to Waiting"
        )


class NotAWriter(Forbidden):
    """An event sent by an actor its machine does not name as a writer of it."""

    code: Literal["not_a_writer"] = "not_a_writer"
    event: str
    actor: str
    writers: list[str]

    def _message(self) -> str:
        return f"{self.event} is sent by {', '.join(self.writers)}, not {self.actor}"


class NotFound(ApiError):
    """A 404: the record the route names does not exist."""

    status: ClassVar[int] = 404
    code: Literal["not_found"] = "not_found"


class UnknownSession(NotFound):
    """A hook post naming a `session` that holds no row under its harness."""

    code: Literal["unknown_session"] = "unknown_session"
    session: str

    def _message(self) -> str:
        return f"StarPulse knows no session {self.session}"


class NotARecord(NotFound):
    """A 404: `ref` names no `noun`, open or archived."""

    code: Literal["not_a_record"] = "not_a_record"
    noun: str
    ref: str

    def _message(self) -> str:
        return f"{self.ref} is not a {self.noun}"


class NotOpen(NotFound):
    """A 404: `ref` names no open `noun`."""

    code: Literal["not_open"] = "not_open"
    noun: str
    ref: str

    def _message(self) -> str:
        return f"{self.ref} is not an open {self.noun}"


class NoRecord(NotFound):
    """A task with no record to read."""

    code: Literal["no_record"] = "no_record"
    task: str

    def _message(self) -> str:
        return f"{self.task} has no record to read"


class NoSessionStart(NotFound):
    """A start on a deployment that launches no session: sessions are off, or no task actor runs to launch one."""

    code: Literal["no_session_start"] = "no_session_start"

    def _message(self) -> str:
        return "this server launches no session: start_sessions is off or no task actor runs"


class NoTaskActor(NotFound):
    """A link ask or a take on a deployment whose task actor does not run."""

    code: Literal["no_task_actor"] = "no_task_actor"

    def _message(self) -> str:
        return "this server links no pull request and gives no session a task: no task actor runs"


class NotHere(NotFound):
    """A 404: `ref` names no `noun` here; `known` lists those that exist."""

    code: Literal["not_here"] = "not_here"
    noun: str
    ref: str
    known: list[str] | None = None

    def _message(self) -> str:
        article = "an" if self.noun[0] in "aeiou" else "a"
        listed = "" if self.known is None else f"; known: {', '.join(self.known)}"
        return f"{self.ref} is not {article} {self.noun} here{listed}"


class NoScheduler(NotFound):
    """A request of the scheduler on an instance running none."""

    code: Literal["no_scheduler"] = "no_scheduler"

    def _message(self) -> str:
        return "this instance runs no scheduler"


class NoDisplaySettings(NotFound):
    """A display-settings request on an instance keeping none."""

    code: Literal["no_display_settings"] = "no_display_settings"

    def _message(self) -> str:
        return "this instance keeps no display settings"


class NoHarnessConfig(NotFound):
    """A harness-config request on an instance keeping none."""

    code: Literal["no_harness_config"] = "no_harness_config"

    def _message(self) -> str:
        return "this instance keeps no harness config (harnesses_file)"


class NoAdapterConfig(NotFound):
    """An adapter read on a server keeping no adapter configuration."""

    code: Literal["no_adapter_config"] = "no_adapter_config"

    def _message(self) -> str:
        return "this server keeps no adapter configuration"


class IncidentOwnerNotOpen(NotFound):
    """An incident whose `owner` is no open task."""

    code: Literal["incident_owner_not_open"] = "incident_owner_not_open"
    owner: str

    def _message(self) -> str:
        return f"the incident owner {self.owner} is not an open task"


class Conflict(ApiError):
    """A 409: a request the state of the board refuses."""

    status: ClassVar[int] = 409
    code: Literal["conflict"] = "conflict"


class PhaseNotCurrent(Conflict):
    """A phase ended on a task that is not in it, or that no call ends."""

    code: Literal["phase_not_current"] = "phase_not_current"
    task: str
    phase: str

    def _message(self) -> str:
        return f"{self.task} is in no phase {self.phase} a call can end"


class SkillConflict(SkillRefusal, Conflict):
    """A 409 a skill satisfies."""

    code: Literal["skill_conflict"] = "skill_conflict"


class DocumentTaskLinkRefused(BadRequest):
    """A SPEC or POSTMORTEM filed under a task, which only a milestone holds."""

    code: Literal["document_task_link_refused"] = "document_task_link_refused"
    type: str
    taskId: str

    def _message(self) -> str:
        return "A SPEC or POSTMORTEM belongs only to a milestone, not to a task."


class DocumentSpecExists(Conflict):
    """A second SPEC of a milestone, where the deployment keeps one."""

    status_name: ClassVar[str] = "ALREADY_EXISTS"
    code: Literal["document_spec_exists"] = "document_spec_exists"
    milestoneId: str

    def _message(self) -> str:
        return "The milestone already has a SPEC; edit it instead."


class StaleEdit(Conflict):
    """An edit refused because a field changed since the page read it: those fields with their current values."""

    code: Literal["stale_edit"] = "stale_edit"
    ident: str | None = None
    opened: str | None = None
    answered: str | None = None
    stale: list[str]
    current: dict[str, Any]

    def _message(self) -> str:
        if self.opened is not None:
            return f"{self.opened} changed since it was opened: {', '.join(self.stale)}"
        if self.answered is not None:
            return f"{self.answered} no longer stores the ask this answer answers"
        if self.ident is None:
            return super()._message()
        return f"{self.ident} changed since you read its {', '.join(self.stale)}: read it again"


class NotLive(Conflict):
    """A dispatch refused because no harness confirms the session live: that session, which a caller may replace."""

    code: Literal["not_live"] = "not_live"
    task: str | None = None
    not_live: str

    def _message(self) -> str:
        if self.task is None:
            return super()._message()
        return f"{self.not_live} is not a session its harness confirms live: only a running session holds {self.task}"


class AskRepeated(Conflict):
    """An ask the operator has already answered, with the answer's `evidence`."""

    code: Literal["ask_repeated"] = "ask_repeated"
    evidence: str

    def _message(self) -> str:
        return f"this ask is already recorded on the task; act on its answer: {self.evidence}"


class FinalSummaryMissing(Conflict):
    """A check of the last open criterion of a task that ships no pull request, which closes it Done, before it has a final summary."""

    code: Literal["final_summary_missing"] = "final_summary_missing"
    task: str

    def _message(self) -> str:
        return (
            f"{self.task} ships no pull request, so checking its last criterion closes it Done: "
            "record its final summary first (`board_edit` `finalSummary`), then check"
        )


class StartedNotReady(Conflict):
    """A move into Ready of a task that was started."""

    code: Literal["started_not_ready"] = "started_not_ready"
    task: str

    def _message(self) -> str:
        only = f"{self.task} was started, and Ready holds only new work"
        return f"{only}: move it to In Progress or Needs attention"


class NoSuchMove(Conflict):
    """A move the machine does not offer from the task's state, with those it does."""

    code: Literal["no_such_move"] = "no_such_move"
    task: str
    state: str
    column: str
    moves: list[str]

    def _message(self) -> str:
        offered = f"its moves are {', '.join(self.moves)}" if self.moves else "it has no moves"
        return f"{self.task} cannot move from {self.state} to {self.column}: {offered}"


class NoSuchTransition(Conflict):
    """An event a machine does not take from the state a thing is in, with those it does; `targets` are where the event
    leads when only the `to` named is wrong."""

    code: Literal["no_such_transition"] = "no_such_transition"
    key: str
    state: str
    event: str
    to: str | None = None
    targets: list[str] = []
    events: list[str]

    def _message(self) -> str:
        if self.targets:
            return f"{self.event} leads {self.key} from {self.state} to {', '.join(self.targets)}, not {self.to}"
        aimed = f" to {self.to}" if self.to else ""
        offered = f"its events are {', '.join(self.events)}" if self.events else "it takes no event"
        return f"{self.key} cannot take {self.event}{aimed} from {self.state}: {offered}"


class CloseNotAllowed(Conflict):
    """A close with a reason by a role the board's `policy.close_with_reason` does not name."""

    code: Literal["close_not_allowed"] = "close_not_allowed"
    task: str
    allowed: list[str]
    role: str

    def _message(self) -> str:
        named = ", ".join(self.allowed) or "no one"
        only = f"a close of {self.task} with a reason is for {named} (its board's policy.close_with_reason): "
        return f"{only}this write is {self.role or 'no named role'}"


class RemoteControlClaim(Conflict):
    """A claim by a project-thread session; a started task names another way on."""

    code: Literal["remote_control_claim"] = "remote_control_claim"
    task: str
    session: str
    started: bool

    def _message(self) -> str:
        way = (
            "it was started: from Waiting move it to In Progress and the task actor resumes its session, "
            "from any other lane the operator moves it"
            if self.started
            else "file it Ready and the scheduler dispatches a VM session, which can then claim it"
        )
        only = f"{self.session} is a Remote Control project-thread session"
        return f"{only}, and only a board-dispatched session claims {self.task}: {way}"


class SessionHolds(Conflict):
    """A session that already holds another task In Progress."""

    code: Literal["session_holds"] = "session_holds"
    task: str
    holds: str

    def _message(self) -> str:
        held = f"this session already holds {self.holds} In Progress"
        return f"{held}: park it, defer it or finish it before dispatching to {self.task}"


class TaskFrozen(Conflict):
    """A dispatch to a frozen task."""

    code: Literal["task_frozen"] = "task_frozen"
    task: str
    by: str
    reason: str

    def _message(self) -> str:
        why = f"{self.task} is frozen by {self.by}: {self.reason}"
        return f"{why}; it takes no dispatch until they or the operator lift the freeze"


class TakeRefused(Conflict):
    """A take the task actor refused, in its words."""

    code: Literal["take_refused"] = "take_refused"
    why: str

    def _message(self) -> str:
        return self.why


class SwitchRefused(Conflict):
    """A switch of account, or of harness by a start, that was refused, in its words."""

    code: Literal["switch_refused"] = "switch_refused"
    why: str

    def _message(self) -> str:
        return self.why


class NotDispatchable(Conflict):
    """A dispatch to a task in a lane that takes none."""

    code: Literal["not_dispatchable"] = "not_dispatchable"
    task: str
    state: str

    def _message(self) -> str:
        only = (
            "a session is dispatched only to a Ready, Needs attention or In Progress task, or a Review one it resumes"
        )
        return f"{self.task} is in {self.state}: {only}"


class AlreadyHeld(Conflict):
    """A dispatch to a task another session holds."""

    code: Literal["already_held"] = "already_held"
    task: str
    holder: str

    def _message(self) -> str:
        return f"{self.task} is already In Progress, held by {self.holder}"


class StartHeld(Conflict):
    """A start on a task whose holder has not ended."""

    code: Literal["start_held"] = "start_held"
    task: str
    holder: str

    def _message(self) -> str:
        only = "a session starts an In Progress task only once its holder's session ended"
        return f"{self.task} is held by {self.holder}: {only}"


class NotStartable(Conflict):
    """A start on a task outside the startable lanes."""

    code: Literal["not_startable"] = "not_startable"
    task: str
    state: str
    startable: list[str]

    def _message(self) -> str:
        names = " or ".join(filter(None, [", ".join(self.startable[:-1]), *self.startable[-1:]]))
        return f"{self.task} is in {self.state}: a session starts only a {names} task"


class StartBlocked(Conflict):
    """A start on a task with open dependencies; `returns_to` is the lane the task actor moves it back to."""

    code: Literal["start_blocked"] = "start_blocked"
    task: str
    state: str
    open: list[str]
    returns_to: str | None

    def _message(self) -> str:
        on = f"{self.task} is in {self.state} on {', '.join(self.open)}"
        if self.returns_to is None:
            return f"{on}: it starts once that is done"
        return f"{on}: the task actor returns it to {self.returns_to}"


class StartAwaitsEvent(Conflict):
    """A start on a Waiting task whose Start Criteria are unmet."""

    code: Literal["start_awaits_event"] = "start_awaits_event"
    task: str
    state: str
    waits: list[str]

    def _message(self) -> str:
        return f"{self.task} is in {self.state} until {' or '.join(self.waits)}: it starts once the event arrives"


class UnknownHarness(Conflict):
    """A start on a harness the deployment does not configure."""

    code: Literal["unknown_harness"] = "unknown_harness"
    harness: str

    def _message(self) -> str:
        return f"{self.harness} is not a configured harness"


class HarnessCannotStart(Conflict):
    """A start on a harness that starts no session, with the reason it gives."""

    code: Literal["harness_cannot_start"] = "harness_cannot_start"
    harness: str
    reason: str

    def _message(self) -> str:
        return self.reason or f"{self.harness} cannot start a session"


class FreezeRefused(Conflict):
    """A request to freeze a task from the session that holds it."""

    code: Literal["freeze_refused"] = "freeze_refused"
    task: str
    reason: str

    def _message(self) -> str:
        return self.reason


class UnfreezeRefused(Conflict):
    """A request to lift a freeze that the freeze does not allow."""

    code: Literal["unfreeze_refused"] = "unfreeze_refused"
    task: str
    reason: str

    def _message(self) -> str:
        return self.reason


class WorkShipped(Conflict):
    """A reopen of a task whose pull request merged."""

    code: Literal["work_shipped"] = "work_shipped"
    task: str

    def _message(self) -> str:
        return f"{self.task} has a merged pull request: its work shipped"


class UnclaimableLane(Conflict):
    """A claim on a task no dispatch would take."""

    code: Literal["unclaimable_lane"] = "unclaimable_lane"

    def _message(self) -> str:
        return "a claim takes a task filed Ready, Needs attention or In Progress, on a board with a Ready lane"


class RefusedPosition(Conflict):
    """A batch create waiting on an earlier create of the batch that was refused."""

    code: Literal["refused_position"] = "refused_position"
    at: int
    position: int

    def _message(self) -> str:
        return f"dependsOnNew[{self.at}]: creates[{self.position}] was refused"


class OpenTwin(Conflict):
    """A create whose title and description an open task already holds."""

    code: Literal["open_twin"] = "open_twin"
    task: str
    lane: str

    def _message(self) -> str:
        return (
            f"REFUSED: {self.task} ({self.lane}) is an open task with this title and text;"
            " resume it instead of creating a task."
        )


class SessionClaimed(Conflict):
    """A second claim by one session in a batch."""

    code: Literal["session_claimed"] = "session_claimed"
    session: str

    def _message(self) -> str:
        return f"a session claims one task: an earlier op of this batch claimed one for {self.session}"


class OnlyDoneReopens(Conflict):
    """A restore that also moves the task."""

    code: Literal["only_done_reopens"] = "only_done_reopens"
    task: str
    lanes: list[str]

    def _message(self) -> str:
        return f"only a Done task reopens, into {' or '.join(self.lanes)}: {self.task} does not"


class AlreadyOpen(Conflict):
    """A restore of a record that is already open."""

    code: Literal["already_open"] = "already_open"
    ident: str

    def _message(self) -> str:
        return f"{self.ident} is already open: it has nothing to restore"


class ArchivedNeedsRestore(Conflict):
    """An edit of an archived record that does not restore it."""

    code: Literal["archived_needs_restore"] = "archived_needs_restore"
    ident: str

    def _message(self) -> str:
        return f"{self.ident} is archived: restore it before you edit it"


class NoSessionService(Conflict):
    """A restart on a server that starts and resumes no session."""

    code: Literal["no_session_service"] = "no_session_service"

    def _message(self) -> str:
        return "this server starts and resumes no session (start_sessions = false)"


class NoHolder(Conflict):
    """A restart of a task no session holds."""

    code: Literal["no_holder"] = "no_holder"
    task: str

    def _message(self) -> str:
        return f"{self.task}: no session holds it"


class HolderNotRunning(Conflict):
    """A restart of a task whose holding `session` is not running."""

    code: Literal["holder_not_running"] = "holder_not_running"
    task: str
    session: str

    def _message(self) -> str:
        return f"{self.task}: session {self.session} is not running; start {self.task} resumes it"


class HolderRestarting(Conflict):
    """A restart of a task whose holding `session` another restart is already stopping or resuming."""

    code: Literal["holder_restarting"] = "holder_restarting"
    task: str
    session: str

    def _message(self) -> str:
        return f"{self.task}: session {self.session} is already being restarted"


class MachineRefused(Conflict):
    """A machine write the store's state refuses, worded by the store."""

    code: Literal["machine_refused"] = "machine_refused"


class RoleInUse(Conflict):
    """A role list that drops a role a live state, an open task or a policy names, worded by the store."""

    code: Literal["role_in_use"] = "role_in_use"


class ListNameInUse(Conflict):
    """A kind or type list that drops a key something live names, worded by the store."""

    code: Literal["list_name_in_use"] = "list_name_in_use"


class Gone(ApiError):
    """A 410: the stream position the client resumes from is no longer held, so it reads the collection again."""

    status: ClassVar[int] = 410
    code: Literal["REREAD"]


class TooLarge(ApiError):
    """A 413: a body over the limit of the route."""

    status: ClassVar[int] = 413
    code: Literal["too_large"] = "too_large"


class BodyTooLarge(TooLarge):
    """A body over the route's byte `limit`."""

    code: Literal["body_too_large"] = "body_too_large"
    limit: int

    def _message(self) -> str:
        return f"a body is at most {self.limit} bytes"


class UnsupportedMedia(ApiError):
    """A 415: a write whose content type is not JSON."""

    status: ClassVar[int] = 415
    code: Literal["unsupported_media"] = "unsupported_media"

    def _message(self) -> str:
        return "A write must be sent as Content-Type: application/json"


class InvalidMachine(Unprocessable):
    """A machine definition that does not compile, worded by the compiler."""

    code: Literal["invalid_machine"] = "invalid_machine"


class InvalidAdapterSettings(Unprocessable):
    """Settings an adapter cannot run, worded by the adapter."""

    code: Literal["invalid_adapter_settings"] = "invalid_adapter_settings"


class BindingUnknownMachine(Unprocessable):
    """A policy binding naming a machine that does not exist."""

    code: Literal["binding_unknown_machine"] = "binding_unknown_machine"
    binding: str
    machine: str

    def _message(self) -> str:
        return f"binding {self.binding}: {self.machine} is not a machine here"


class BindingUnknownEvent(Unprocessable):
    """A policy binding naming an event its machine lacks."""

    code: Literal["binding_unknown_event"] = "binding_unknown_event"
    binding: str
    machine: str
    event: str

    def _message(self) -> str:
        return f"binding {self.binding}: {self.machine} has no event {self.event}"


class ProofUnaccepted(Unprocessable):
    """A criterion's `event` proof naming a machine or event StarPulse accepts no events for."""

    code: Literal["proof_unaccepted"] = "proof_unaccepted"
    machine: str
    event: str

    def _message(self) -> str:
        return (
            f"no machine {self.machine} posts an event {self.event} here: name a machine StarPulse accepts events for "
            "and one of its events"
        )


class ProofRefused(Unprocessable):
    """A write that meets a criterion its writer may not: `deed` on criterion `number` of `task`, which `proof` proves."""

    code: Literal["proof_refused"] = "proof_refused"
    task: str
    number: int | None
    proof: str
    deed: Deed

    def _message(self) -> str:
        criterion = f"{self.task} criterion {'(new)' if self.number is None else f'#{self.number}'}"
        if self.deed == "no_reason":
            return f"{criterion} is struck with no reason: say why after the closing ~~"
        if self.deed == "approval":
            return f"{criterion} takes no approval from this writer: a session records the operator's words as their answer"
        if self.proof != "sign-off" and self.deed in ("removal", "rewording"):
            return (
                f"{criterion} stays on its task as it is worded, so this {self.deed} is refused: strike it with a reason, "
                "`~~<its text>~~ <reason>`, and add any new wording as a new criterion, which the strike names in `evidence.to`"
            )
        if self.proof == ProofKind.SIGN_OFF:
            met = "only the operator approves, strikes or removes it"
        else:
            met = "only that event meets it: with nothing to deliver, strike it with a reason"
        return f"{criterion} is proven by {self.proof}, so this {self.deed} is refused: {met}"


class StrikeLost(Unprocessable):
    """A strike that went to criterion `number` of `task`, which is the struck one or none of the task's."""

    code: Literal["strike_lost"] = "strike_lost"
    task: str
    number: int
    numbers: list[int]

    def _message(self) -> str:
        has = ", ".join(map(str, self.numbers)) or "none"
        return f"a strike cannot go to {self.task} criterion #{self.number}: `evidence.to` names one of {has}"


class BindingUnknownState(Unprocessable):
    """A policy binding naming a state its machine lacks."""

    code: Literal["binding_unknown_state"] = "binding_unknown_state"
    binding: str
    machine: str
    state: str

    def _message(self) -> str:
        return f"binding {self.binding}: {self.machine} has no state {self.state}"


class BindingUnknownFact(Unprocessable):
    """A policy binding on a condition fact the task actor does not derive."""

    code: Literal["binding_unknown_fact"] = "binding_unknown_fact"
    binding: str
    fact: str

    def _message(self) -> str:
        return f"binding {self.binding}: nothing records the fact {self.fact}"


class BindingUnknownField(Unprocessable):
    """A policy binding on the change of a field no task change raises."""

    code: Literal["binding_unknown_field"] = "binding_unknown_field"
    binding: str
    field: str

    def _message(self) -> str:
        return f"binding {self.binding}: nothing records a change of {self.field}"


class BindingUnknownKind(Unprocessable):
    """A policy binding naming a kind the owner's list lacks."""

    code: Literal["binding_unknown_kind"] = "binding_unknown_kind"
    binding: str
    kind: str

    def _message(self) -> str:
        return f"binding {self.binding}: the kind list has no {self.kind}"


class BindingUnknownType(Unprocessable):
    """A policy binding naming a type the owner's list lacks."""

    code: Literal["binding_unknown_type"] = "binding_unknown_type"
    binding: str
    type: str

    def _message(self) -> str:
        return f"binding {self.binding}: the type list has no {self.type}"


class UndeclaredPhase(Unprocessable):
    """A kind's path naming a phase no phase machine declares."""

    code: Literal["undeclared_phase"] = "undeclared_phase"
    kind: str
    phase: str

    def _message(self) -> str:
        return f"the path of {self.kind} names {self.phase}, which no phase machine declares"


class UnknownEvent(Unprocessable):
    """An event a machine does not declare."""

    code: Literal["unknown_event"] = "unknown_event"
    machine: str
    event: str
    events: list[str]

    def _message(self) -> str:
        return f"machine {self.machine} declares no event {self.event}; its events are {', '.join(self.events)}"


class SeveralTargets(Unprocessable):
    """An event that leads to several states from the one a thing is in. `chooses` says whether a move of the machine
    may name one: only the Board records which state was meant."""

    code: Literal["several_targets"] = "several_targets"
    event: str
    state: str
    targets: list[str]
    chooses: bool

    def _message(self) -> str:
        fix = "name one in `to`" if self.chooses else "the machine needs an event of its own for each"
        return f"{self.event} leads from {self.state} to {', '.join(self.targets)}: {fix}"


class UndeclaredOutcome(Unprocessable):
    """A phase ended with an outcome it does not declare."""

    code: Literal["undeclared_outcome"] = "undeclared_outcome"
    phase: str
    outcome: str
    declared: str

    def _message(self) -> str:
        if not self.declared:
            return f"{self.phase} declares no outcome"
        return f"{self.phase} ends on {self.declared}, not {self.outcome}"


class BindingNeedsTask(Unprocessable):
    """A policy binding on a machine whose moves name no task, with an action or a condition that reads one."""

    code: Literal["binding_needs_task"] = "binding_needs_task"
    binding: str
    machine: str

    def _message(self) -> str:
        return (
            f"binding {self.binding}: a {self.machine} move has no task, so it takes a run_command or a create_task and no"
            " condition"
        )


class BindingFilesOnTask(Unprocessable):
    """A `create_task` policy binding on a hook point that names a task: it files only on a milestone move."""

    code: Literal["binding_files_on_task"] = "binding_files_on_task"
    binding: str

    def _message(self) -> str:
        return f"binding {self.binding}: create_task files a task on a milestone move; this hook point names a task"


class BindingNeedsCondition(Unprocessable):
    """A refuse binding with no condition."""

    code: Literal["binding_needs_condition"] = "binding_needs_condition"
    binding: str

    def _message(self) -> str:
        return f"binding {self.binding}: a refuse binding needs a condition"


class BindingRuleUnloadable(Unprocessable):
    """A binding whose write rule the board cannot load, or whose condition does not compile, with the loader's `reason`."""

    code: Literal["binding_rule_unloadable"] = "binding_rule_unloadable"
    binding: str
    reason: str

    def _message(self) -> str:
        return f"binding {self.binding}: {self.reason}"


class PolicyMeaningTaken(Unprocessable):
    """A policy's `roles` naming a meaning another policy names."""

    code: Literal["policy_meaning_taken"] = "policy_meaning_taken"
    meaning: str
    policy: str

    def _message(self) -> str:
        return f"the policy {self.policy} already names the meaning {self.meaning}"


class PolicyUnknownRole(Unprocessable):
    """A policy's `roles` naming a role the owner's list does not hold."""

    code: Literal["policy_unknown_role"] = "policy_unknown_role"
    role: str

    def _message(self) -> str:
        return f"the role list holds no role {self.role}"


class BindingsOverlap(Unprocessable):
    """Rules that could move one task at once, each pair named in `pairs`; one `possibly overlaps` where its tests cannot
    be compared."""

    code: Literal["bindings_overlap"] = "bindings_overlap"
    pairs: list[str]

    def _message(self) -> str:
        return f"rules that could move one task at once: {'; '.join(self.pairs)}"


class BindingTwice(Unprocessable):
    """A policy listing one binding twice."""

    code: Literal["binding_twice"] = "binding_twice"
    binding: str

    def _message(self) -> str:
        return f"binding {self.binding} is listed twice"


class PolicyNameMismatch(Unprocessable):
    """A policy body naming another policy than its path."""

    code: Literal["policy_name_mismatch"] = "policy_name_mismatch"
    named: str
    path: str

    def _message(self) -> str:
        return f"the body names {self.named}, the path {self.path}"


class PolicyUnknownAdapter(Unprocessable):
    """A policy requiring an adapter this server does not know."""

    code: Literal["policy_unknown_adapter"] = "policy_unknown_adapter"
    adapter: str

    def _message(self) -> str:
        return f"requires {self.adapter}, which is no adapter here"


class StaleClient(_Api):
    """The commit a client older than the served release sent, "" when it sent none, and the release's."""

    client: str
    served: str


class UnknownField(InvalidBody):
    """A 422 for a key the route does not take: the key, those it `accepts`, and the client when it is a stale one."""

    code: Literal["unknown_field"] = "unknown_field"
    field: str
    accepts: list[str]
    client_stale: StaleClient | None = None

    def _message(self) -> str:
        said = self._worded(next(fault for fault in self.detail if fault.type == "extra_forbidden"))
        if (stale := self.client_stale) is None:
            return said
        sent = f"commit {stale.client[:10]}" if stale.client else "no commit"
        older = f"This client ({sent}) is older than the served release ({stale.served[:10]}): rebase onto it."
        return f"{said}. {older}"


class Unimplemented(ApiError):
    """A 501: a deployment that does not offer the route."""

    status: ClassVar[int] = 501
    code: Literal["unimplemented"] = "unimplemented"


class NoDispatchEvents(Unimplemented):
    """A dispatch on a deployment that publishes none; `claim` is set when a create asked for it."""

    code: Literal["no_dispatch_events"] = "no_dispatch_events"
    claim: bool

    def _message(self) -> str:
        only = "this deployment publishes no dispatch events"
        return f"{only}, so a create takes no claim" if self.claim else only


class NoIncidentOpen(Unimplemented):
    """An incident open on a server whose task actor is off."""

    code: Literal["no_incident_open"] = "no_incident_open"

    def _message(self) -> str:
        return "this server opens no incident: its task actor is off"


class BadGateway(ApiError):
    """A 502: a service the write relies on refused it."""

    status: ClassVar[int] = 502
    code: Literal["bad_gateway"] = "bad_gateway"


class PhaseNotAppended(BadGateway):
    """A phase's end the event log did not append."""

    code: Literal["phase_not_appended"] = "phase_not_appended"
    task: str
    event: str

    def _message(self) -> str:
        return f"the event log refused {self.event} of {self.task}: send it again"


class TransitionNotAppended(BadGateway):
    """A move of a machine the event log did not append."""

    code: Literal["transition_not_appended"] = "transition_not_appended"
    key: str
    event: str

    def _message(self) -> str:
        return f"the event log refused {self.event} of {self.key}: send it again"


class DispatchNotAppended(BadGateway):
    """A dispatch the event log did not append."""

    code: Literal["dispatch_not_appended"] = "dispatch_not_appended"
    task: str
    session: str

    def _message(self) -> str:
        return f"the event log refused the dispatch of {self.session} to {self.task}: dispatch again"


class Unavailable(ApiError):
    """A 503: the board cannot take the write now; send it again after `Retry-After` seconds."""

    status: ClassVar[int] = 503
    code: Literal["unavailable"] = "unavailable"


class DatabaseLocked(Unavailable):
    """A write refused by a locked database, with what holds the lock where known."""

    code: Literal["database_locked"] = "database_locked"
    holders: list[str]

    def _message(self) -> str:
        held = "".join(f" ({holder})" for holder in self.holders)
        return f"the database is locked{held}; send the create again"


class NeedsTaskIds(BadRequest):
    """A park on tasks that names no task ids."""

    code: Literal["needs_task_ids"] = "needs_task_ids"

    def _message(self) -> str:
        shape = '{"changes": {"dependencies": ["TASK-N"]}}'
        return f"a park on tasks needs a non-empty list of task ids: {shape}"


class NeedsEventSubjects(BadRequest):
    """A park until events that names no event subject an alert, a deploy, a job or a pull request emits."""

    code: Literal["needs_event_subjects"] = "needs_event_subjects"

    def _message(self) -> str:
        return (
            "until needs a non-empty list of event subjects an alert, a deploy, a job or a pull request emits, as in "
            "`--until starpulse.<board>.deploy.web.applied` or `--until starpulse.<board>.pr.<n>.merged`; a task wakes "
            "on events only, so a data condition "
            "(a prom query, a date) needs an alert rule that emits one; to wait on a task use "
            "`--until-task TASK-N`, and use `--operator` only for a question the operator must answer"
        )


class InvalidAsk(BadRequest):
    """A park on the operator whose question breaks the ask's shape: the `field` path it breaks and why. A fault of the
    ask's fields also carries the ask's JSON `schema`."""

    code: Literal["invalid_ask"] = "invalid_ask"
    field: str
    message: str

    def _message(self) -> str:
        return f"invalid request: {self.field}: {self.message}"


class SourceRefused(Forbidden):
    """A write of `what` from `source`, an address outside the server's `writers`; "" is an unknown address."""

    code: Literal["source_refused"] = "source_refused"
    what: str
    source: str

    def _message(self) -> str:
        named = self.source or "an unknown address"
        return f"{self.what} answers only the networks this server's writers setting names, not {named}"


class ForeignOrigin(Forbidden):
    """A write sent from a page this server did not serve."""

    code: Literal["foreign_origin"] = "foreign_origin"

    def _message(self) -> str:
        return "A write answers only a page this server served: its origin is not this server's"


class NotOnBoard(NotFound):
    """A `task` the board does not hold."""

    code: Literal["not_on_board"] = "not_on_board"
    task: str

    def _message(self) -> str:
        return f"{self.task} is not on the board"


class SelfWait(Conflict):
    """A task parked on itself."""

    code: Literal["self_wait"] = "self_wait"
    task: str

    def _message(self) -> str:
        return f"{self.task} cannot wait on itself"


class WaitCycle(Conflict):
    """A task parked on `on`, which already waits on it through `chain`."""

    code: Literal["wait_cycle"] = "wait_cycle"
    task: str
    on: str
    chain: list[str]

    def _message(self) -> str:
        return f"{self.task} cannot wait on {self.on}: it closes a cycle {' -> '.join(self.chain)}"


class BlockCycle(Conflict):
    """A new task made to block `on`, which it already reaches through its dependencies by `chain`."""

    code: Literal["block_cycle"] = "block_cycle"
    on: str
    chain: list[str]

    def _message(self) -> str:
        return f"the new task cannot block {self.on}: it closes a cycle {' -> '.join(self.chain)}"


class AlreadyDone(Conflict):
    """A wait or block on a `task` that is Done; `consequence` says what that leaves nothing to do."""

    code: Literal["already_done"] = "already_done"
    task: str
    consequence: str

    def _message(self) -> str:
        return f"{self.task} is already Done: {self.consequence}"


class Archived(Conflict):
    """A wait or block on an archived `task`, which never reaches Done."""

    code: Literal["archived"] = "archived"
    task: str

    def _message(self) -> str:
        return f"{self.task} is archived, so it never reaches Done"


class NotBlockable(Conflict):
    """A block of a `task` in a lane that takes no new dependency."""

    code: Literal["not_blockable"] = "not_blockable"
    task: str
    state: str

    def _message(self) -> str:
        return f"{self.task} is {self.state}: only a Ready, Waiting or started task can be blocked"


class NoCriterion(Conflict):
    """A wait on criterion `number` of a `task` that has none."""

    code: Literal["no_criterion"] = "no_criterion"
    task: str
    number: str
    numbers: list[int]

    def _message(self) -> str:
        has = ", ".join(map(str, self.numbers)) or "none"
        return f"{self.task} has no criterion #{self.number} to wait for: it has {has}"


class CriterionChecked(Conflict):
    """A wait on criterion `number` of a `task` that is already checked."""

    code: Literal["criterion_checked"] = "criterion_checked"
    task: str
    number: str

    def _message(self) -> str:
        return f"{self.task} criterion #{self.number} is already checked: there is nothing to wait for"


class NeverFires(Conflict):
    """A wait on an event subject nothing publishes, or no alert, deploy, job or pull request has posted: `reason` says which."""

    code: Literal["never_fires"] = "never_fires"
    reason: str

    def _message(self) -> str:
        return self.reason


class OwnPullMerge(Conflict):
    """A park until the merge of a pull request that is the parked task's own work, which belongs in Review."""

    code: Literal["own_pull_merge"] = "own_pull_merge"
    task: str
    number: int

    def _message(self) -> str:
        return (
            f"pull request {self.number} is {self.task}'s own work, so its merge is the operator's and {self.task} "
            "belongs in Review, not Waiting: check each criterion you have met and end your turn; the board moves it to "
            "Review once the pull request is ready"
        )


class UnknownMilestone(Conflict):
    """A create naming `milestone`, which is no open milestone's m-N id."""

    code: Literal["unknown_milestone"] = "unknown_milestone"
    milestone: str

    def _message(self) -> str:
        return (
            f"no open milestone has the id {self.milestone!r}: name an open milestone by its m-N id "
            "(`board_milestones` with `filter: closed=false` lists them), or leave the milestone out"
        )


class NotParkable(Conflict):
    """A park of a `task` in a `state` the park does not reach; `way` is the way on for that lane, "" for none."""

    code: Literal["not_parkable"] = "not_parkable"
    task: str
    state: str
    way: str = ""

    def _message(self) -> str:
        only = "only an In Progress task can be parked (one waiting on a task or an event settles in Waiting)"
        return f"{only}: {self.task} is {self.state}{self.way}"


class AskNotWithdrawn(Conflict):
    """A withdrawal of a `task`'s ask the board refuses, for the reason `why`."""

    code: Literal["ask_not_withdrawn"] = "ask_not_withdrawn"
    task: str
    why: str

    def _message(self) -> str:
        return f"{self.task}'s ask is not withdrawn: {self.why}"


class CriterionWaitLane(Conflict):
    """A wait on one `criterion` of a task that is not In Progress."""

    code: Literal["criterion_wait_lane"] = "criterion_wait_lane"
    criterion: str

    def _message(self) -> str:
        return f"a criterion wait ({self.criterion}) parks In Progress work only; wait on the whole task"


class NoParkLane(Conflict):
    """A park of a `task` for a `reason` whose lane the board's machine does not have."""

    code: Literal["no_park_lane"] = "no_park_lane"
    task: str
    reason: str

    def _message(self) -> str:
        return f"this board's machine has no lane to park {self.task} in for {self.reason}"


class HeldByAnother(Conflict):
    """A write of a `task` by `session` while `holder`, another session, holds it In Progress."""

    code: Literal["held_by_another"] = "held_by_another"
    task: str
    holder: str
    session: str

    def _message(self) -> str:
        return f"{self.task} is held by {self.holder}, not by this session ({self.session}): only its holder writes it"


class UnknownDependency(Unprocessable):
    """A task made to depend on `tasks`, none of which answers to a task."""

    code: Literal["unknown_dependency"] = "unknown_dependency"
    tasks: list[str]

    def _message(self) -> str:
        return f"depends on {', '.join(self.tasks)}, which no task answers to"


class UnknownRelatedTask(Unprocessable):
    """A relation naming `tasks`, none of which answers to another task."""

    code: Literal["unknown_related_task"] = "unknown_related_task"
    tasks: list[str]

    def _message(self) -> str:
        return f"relates to {', '.join(self.tasks)}, which no other task answers to"


class Replaying(Unavailable):
    """A write of a `task` the board does not hold yet because it is still replaying its feed: send it again."""

    code: Literal["replaying"] = "replaying"
    task: str

    def _message(self) -> str:
        return f"{self.task} is not on the board yet: the board is replaying its feed, retry"


class NoPolicyStore(Unavailable):
    """A policy request on a server keeping no policy store."""

    code: Literal["no_policy_store"] = "no_policy_store"

    def _message(self) -> str:
        return "this server keeps no policy store"


class NoMachineStore(Unavailable):
    """A machine write on a server keeping no machine store."""

    code: Literal["no_machine_store"] = "no_machine_store"

    def _message(self) -> str:
        return "this server keeps no machine store"


class NoAdapterStore(Unavailable):
    """An adapter write on a server keeping no adapter configuration."""

    code: Literal["no_adapter_store"] = "no_adapter_store"

    def _message(self) -> str:
        return "this server keeps no adapter configuration"


class StoreMigrating(Unavailable):
    """A write refused while `starpulse migrate` holds the store, with what it `holds`."""

    code: Literal["store_migrating"] = "store_migrating"
    holds: str

    def _message(self) -> str:
        return f"the database is locked: {self.holds}"


class TakeUnconfirmed(Unavailable):
    """A take the task actor did not answer in time: the task may still be held, and asking again is safe."""

    code: Literal["take_unconfirmed"] = "take_unconfirmed"
    task: str

    def _message(self) -> str:
        return f"the task actor has not answered for {self.task}: ask again"


class SwitchUnconfirmed(Unavailable):
    """A switch the task actor did not answer in time. Unlike other `Unavailable` it carries no `Retry-After`: the
    switch may have been made, so read the Task's sessions before asking again."""

    code: Literal["switch_unconfirmed"] = "switch_unconfirmed"
    task: str

    def _message(self) -> str:
        return f"the task actor has not answered for {self.task}: read its sessions before asking again"


class LinkUnconfirmed(Unavailable):
    """A link ask the task actor did not answer in time: the link may still be written, and asking again is safe."""

    code: Literal["link_unconfirmed"] = "link_unconfirmed"
    task: str

    def _message(self) -> str:
        return f"the task actor has not answered for {self.task}: ask again"


class SessionsUnavailable(Unavailable):
    """A session's report or collection the event stream cannot take now: nothing was recorded or marked delivered."""

    code: Literal["sessions_unavailable"] = "sessions_unavailable"

    def _message(self) -> str:
        return "the event stream does not answer; send this again shortly"


class ChangesUnavailable(Unavailable):
    """A changes read the Board cannot serve now."""

    code: Literal["changes_unavailable"] = "changes_unavailable"

    def _message(self) -> str:
        return "the Board's changes are unavailable; retry shortly"


class WriteOutcomeUnknown(ApiError):
    """A 503: the writer did not answer, so the write may have been saved. Not `Unavailable`: it asks no client to send
    the write again."""

    status: ClassVar[int] = 503
    code: Literal["write_outcome_unknown"] = "write_outcome_unknown"

    def _message(self) -> str:
        return "the write may have been saved; check before sending it again"


class DeadlineExceeded(ApiError):
    """A 504: a read that was not answered within the server's time limit."""

    status: ClassVar[int] = 504
    code: Literal["deadline_exceeded"] = "deadline_exceeded"

    def _message(self) -> str:
        return "the server did not answer within its time limit"


class ProfileViolation(_Api):
    """One rule of the validation profile that a written kind, type or description failed."""

    field: str = Field(description="The profile field the rule checks: `kind`, `type` or `description`.")
    rule: str = Field(description="The rule, by its field and position in the profile, such as `kind[0]`.")
    template: str = Field(description="The template the rule uses, such as `ENUM`.")
    version: int = Field(description="The version of that template.")
    revision: int = Field(description="The revision of the applied profile that judged the value.")
    message: str = Field(description="Why the value fails, after the rule's own message where it has one.")
    allowed: list[str] | None = Field(None, description="The values an `ENUM` rule takes.")
    missing: list[str] | None = Field(None, description="What a `MARKDOWN` rule finds missing, by section.")
    request: SkipJsonSchema[int | None] = Field(None, description="The position of the refused item of a batch.")


class ValidationProfile(BadRequest):
    """A kind, type or description the validation profile refuses, naming every rule it fails."""

    code: Literal["validation_profile"] = "validation_profile"
    violations: list[ProfileViolation]

    def _message(self) -> str:
        return "; ".join(
            f"{'' if each.request is None else f'requests[{each.request}]: '}{each.field}: {each.message}"
            for each in self.violations
        )


#: The refusals of each status, the plain one first then each cause. Every write route declares these; a read declares
#: its 4xx ones together.
REFUSED: dict[int, tuple[type[ApiError], ...]] = {
    400: (
        BadRequest,
        SkillBadRequest,
        ValidationProfile,
        MissingReason,
        NoHarness,
        UnknownStartMode,
        ReasonWithoutDone,
        NotEditable,
        NoEtag,
        EmptyPatch,
        ReopenWithOthers,
        NeedsTaskIds,
        NeedsEventSubjects,
        InvalidAsk,
        TitleMissing,
        DocumentTaskLinkRefused,
        NoIncidentSession,
        IncidentCitesNothing,
        IncidentTopicUndeclared,
        InvalidSetting,
        AdminUsage,
        HarnessesUsage,
        SelectedCannotStart,
    ),
    401: (Unauthorized, BadAgentKey),
    403: (Forbidden, MoveRequestRefused, SourceRefused, ForeignOrigin),
    404: (
        NotFound,
        NotARecord,
        NotOpen,
        NoRecord,
        NoSessionStart,
        NoTaskActor,
        NotHere,
        NoScheduler,
        NoDisplaySettings,
        NoHarnessConfig,
        NoAdapterConfig,
        NotOnBoard,
        UnknownSession,
        IncidentOwnerNotOpen,
    ),
    409: (
        Conflict,
        SkillConflict,
        StaleEdit,
        DocumentSpecExists,
        NotLive,
        AskRepeated,
        FinalSummaryMissing,
        StartedNotReady,
        NoSuchMove,
        CloseNotAllowed,
        RemoteControlClaim,
        SessionHolds,
        TaskFrozen,
        NotDispatchable,
        TakeRefused,
        SwitchRefused,
        AlreadyHeld,
        StartHeld,
        NotStartable,
        StartBlocked,
        StartAwaitsEvent,
        UnknownHarness,
        HarnessCannotStart,
        FreezeRefused,
        UnfreezeRefused,
        WorkShipped,
        UnclaimableLane,
        RefusedPosition,
        OpenTwin,
        RoleInUse,
        SessionClaimed,
        OnlyDoneReopens,
        SelfWait,
        WaitCycle,
        BlockCycle,
        AlreadyDone,
        Archived,
        NotBlockable,
        NoCriterion,
        CriterionChecked,
        NeverFires,
        OwnPullMerge,
        UnknownMilestone,
        NotParkable,
        AskNotWithdrawn,
        CriterionWaitLane,
        NoParkLane,
        HeldByAnother,
        AlreadyOpen,
        ArchivedNeedsRestore,
        NoSessionService,
        NoHolder,
        HolderNotRunning,
        HolderRestarting,
        PhaseNotCurrent,
        PhaseNotAppended,
        MachineRefused,
        ListNameInUse,
    ),
    413: (TooLarge, BodyTooLarge),
    415: (UnsupportedMedia,),
    422: (
        Unprocessable,
        InvalidBody,
        UnknownField,
        UnknownDependency,
        UnknownRelatedTask,
        InvalidMachine,
        InvalidAdapterSettings,
        BindingUnknownMachine,
        BindingUnknownEvent,
        ProofUnaccepted,
        ProofRefused,
        StrikeLost,
        BindingUnknownState,
        BindingUnknownFact,
        BindingUnknownField,
        BindingUnknownKind,
        BindingUnknownType,
        UndeclaredPhase,
        UndeclaredOutcome,
        BindingNeedsCondition,
        BindingNeedsTask,
        BindingFilesOnTask,
        BindingRuleUnloadable,
        BindingsOverlap,
        BindingTwice,
        PolicyMeaningTaken,
        PolicyUnknownRole,
        PolicyNameMismatch,
        PolicyUnknownAdapter,
    ),
    501: (Unimplemented, NoDispatchEvents, NoIncidentOpen),
    502: (BadGateway, DispatchNotAppended, PhaseNotAppended),
    503: (
        Unavailable,
        DatabaseLocked,
        Replaying,
        NoPolicyStore,
        NoMachineStore,
        NoAdapterStore,
        StoreMigrating,
        ChangesUnavailable,
        SessionsUnavailable,
        WriteOutcomeUnknown,
        LinkUnconfirmed,
        TakeUnconfirmed,
        SwitchUnconfirmed,
    ),
}


def relayed(status: int, error: str, close: bool = False) -> Refusal:
    """The plain `Refusal` of `status` for an `error` another service worded."""
    return Refusal(status, REFUSED.get(status, (ApiError,))[0](error=error), close)
