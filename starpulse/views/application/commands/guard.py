"""The guards every write shares: who wrote it, whether its task is placed, a body parsed through its request model and the
refusal of a request another web page may have sent.

A write that names a task the feed has not placed waits up to `REPLAY_WAIT_S` for a replay in progress, then answers 503
with `Retry-After`, which a client sends again, never 404 for a task the replay has yet to reach. Every handler parses its
body through the request model it is declared with (`with_request`, `contracts.api.dto.requests`): a body that is not
JSON, not an object, or holds an unnamed key, a field of the wrong type or a blank `actor`, `session` or `harness` answers
422 `invalid request: <field>: <reason>` for its first fault (a key the route does not take first), whatever the route's own "400 for" list names."""

import functools
import ipaddress
import json
import logging
import os
import sys
import threading
from collections.abc import Callable, Generator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import TYPE_CHECKING, Any, Concatenate, NamedTuple
from urllib.parse import urlsplit

from pydantic import BaseModel, ValidationError

from starpulse.board.model import write_steps
from starpulse.board.model.board_feed import BoardFeed
from starpulse.board.model.writes import (
    AGENT,
    ANONYMOUS,
    OPERATOR,
    Written,
)
from starpulse.contracts.api.dto import errors
from starpulse.contracts.api.dto.errors import (
    ForeignOrigin,
    HeldByAnother,
    NotOnBoard,
    Refusal,
    Replaying,
    SkillConflict,
    SourceRefused,
    StaleEdit,
    UnsupportedMedia,
)
from starpulse.contracts.api.dto.requests import (
    TaskStartRequest,
    _Writer,
)
from starpulse.contracts.api.dto.v1.tasks import TaskLinkRequestV1, TaskTakeRequestV1
from starpulse.contracts.requests.refusals import PROFILE_FAULT
from starpulse.contracts.requests.writer import agent_writer, name_writer, writer, writer_name
from starpulse.contracts.values.store_values import Harness
from starpulse.machine_engine.model.state_roles import WORKING
from starpulse.views.model.writers import DEFAULT_WRITERS

if TYPE_CHECKING:  # annotation only: a runtime import would put the scheduler in the Delivery worker's import closure
    pass

logger = logging.getLogger(__name__)


#: The networks a write may come from: no write needs a token, so the page's reach is this list (the React/Vite ADR).
#: The API sets it from its config's `writers`.
writers = tuple(map(ipaddress.ip_network, DEFAULT_WRITERS))


#: A batch of patches and a link write hold this, so two of them never hold each other's tasks in turn. Each then takes the
#: `recording_of` of its tasks, which a lone save holds alone from reading its task's record to writing: two browsers saving
#: one task cannot both pass the stale check, and saves of different tasks do not wait on each other.
EDIT_LOCK = threading.RLock()


#: Makes one step of a compare and the write that follows it: a doc or milestone patch against its base, and an
#: `/api/v1` policy write against its `etag` or a free name, among the writes that hold it. A machine write holds it too,
#: so it and a policy write cannot each pass the rule overlap check against what the other replaces.
PATCH_LOCK = threading.Lock()


#: How long a task write waits, in seconds, for a restarted instance's replay to place its task before it answers 503.
REPLAY_WAIT_S = 5.0
#: Seconds a client is asked, in `Retry-After`, to wait before it sends again a write answered 503.
RETRY_AFTER_S = 3


def held_task(feed: BoardFeed, task: str, *, lean: bool = False) -> dict | None:
    """The open task `task` as the feed holds it (a cold done task as its stub), waiting up to `REPLAY_WAIT_S` for a
    replay that has not placed it. A `lean` answer judges none of the task's moves: for a caller that reads its state.

    A restarted instance serves before it has read its stream, when a task it holds is absent only because the replay
    has not reached it; the wait ends at the replay, and a feed that is not replaying answers at once.
    """
    if (task_row := feed.held(task, lean=lean)) is None and feed.wait_replayed(REPLAY_WAIT_S):
        feed.repin()  # a miss a write holds is one the replay may have since placed
        task_row = feed.held(task, lean=lean)
    return task_row


def held_state(feed: BoardFeed, task: str) -> str | None:
    """`held_task`'s state of `task`, read from its row alone, waiting for a replay as `held_task` does."""
    held = held_fields(feed, task)
    return None if held is None else held["state"]


def held_fields(feed: BoardFeed, task: str) -> dict | None:
    """`held_task`'s `state`, `assignee`, `dependencies` and `archived` of `task`, read from its row alone: a write that
    judges only those skips the card's readiness and pull-link reads."""
    if (held := feed.held_fields(task)) is None and feed.wait_replayed(REPLAY_WAIT_S):
        feed.repin()
        held = feed.held_fields(task)
    return None if held is None or (held["archived"] and held["state"] != feed.roles.resting_end) else held


def checked[M: BaseModel](model: type[M], validate: Callable[[], M]) -> M:
    """What `validate` reads as the `model` a route takes; raises its 422 `Refusal`."""
    try:
        return validate()
    except ValidationError as error:
        raise invalid(error, model) from error


@contextmanager
def naming(at: int) -> Generator[None]:
    """A refusal the block raises names the item of a batch's `requests` it refuses, at `at`."""
    try:
        yield
    except Refusal as refused:
        model = refused.model
        refused.model = model.model_copy(update={"request": at, "error": f"requests[{at}]: {model.error}"})
        raise


def checked_query[M: BaseModel](model: type[M], query: Mapping[str, list[str]]) -> M:
    """The `model` a list's query string makes, the last value of a repeated parameter winning; raises its 422 `Refusal`."""
    return checked(model, lambda: model.model_validate({name: given[-1] for name, given in query.items()}))


def taken(written: Written) -> None:
    """Raise the 409 for a write the board refused."""
    if not written.ok:
        raise SkillConflict(error=written.output, skill=written.skill, rule=written.rule).refused()


def current_etag(ident: str, sent: str, held: str | None) -> None:
    """Raise the 409 for an edit of `ident` over an etag that is not the one it has in `held`."""
    if sent != held:
        raise StaleEdit(ident=ident, stale=["etag"], current={}).refused()


def not_held(feed: BoardFeed, task: str) -> Refusal:
    """The refusal for a task `held_task` did not find: 503, which a client sends again, while the replay has not ended,
    else 404."""
    if feed.wait_replayed(0):
        logger.warning("%s not on the board: 404 from pid %d", task, os.getpid())
        return NotOnBoard(task=task).refused()
    return Replaying(task=task).refused()


def may_write(source: str) -> bool:
    try:
        address = ipaddress.ip_address(source)
    except ValueError:
        return False
    return any(address in net for net in writers)


def source_refusal(what: str, source: str) -> Refusal:
    """The 403 for `what` written from `source`, an address outside `writers`."""
    return SourceRefused(what=what, source=source).refused()


#: The commit the client of the write in hand names in `X-StarPulse-Client-Commit`, "" when it names none.
client_commit: ContextVar[str] = ContextVar("client_commit", default="")


@functools.cache
def served_commit() -> str:
    """The commit the served release was built from, or "" outside a release (a checkout run in place)."""
    try:
        return Path(sys.prefix, "release-commit").read_text().strip()
    except OSError:
        return ""


def _stale() -> errors.StaleClient | None:
    """The client of a key the route does not take, when it is on another commit than the served release; None when it is
    that release or the server is no release: the client is then the one at fault, not stale."""
    if not (served := served_commit()) or (client := client_commit.get()) == served:
        return None
    return errors.StaleClient(client=client, served=served)


def _refused_by_profile(faults: list[errors.FieldFault]) -> Refusal:
    """The 400 for a body whose only faults are the validation profile's: every violation, each naming its batch item."""
    violations: list[dict[str, Any]] = []
    for fault in faults:
        item = {"request": fault.loc[1]} if fault.loc[0] == "requests" else {}
        violations += [violation | item for violation in (fault.ctx or {})["violations"]]
    first = {"request": violations[0]["request"]} if "request" in violations[0] else {}
    return errors.ValidationProfile(violations=violations, **first).refused()


def invalid(error: ValidationError, model: type[BaseModel]) -> Refusal:
    """The 422 for a body its request model refuses: every fault under `detail`, a key the route does not take before any
    other, with the model's name and the JSON schema a valid value of the first fault's field meets (none for a fault in
    no field: the whole request's schema would answer nothing it asked). A key the route does not take is an
    `UnknownField` naming the keys its place accepts, and the client as stale when it is on another commit."""
    faults = sorted(errors.FieldFault.listed(error), key=lambda fault: fault.type != "extra_forbidden")
    if all(fault.type == PROFILE_FAULT for fault in faults):
        return _refused_by_profile(faults)
    loc = tuple(faults[0].loc)
    schema = model.model_json_schema()
    fields: dict[str, Any] = {"detail": faults, "model": error.title}
    if loc:
        fields["schema"] = _schema_at(schema, loc)
    if faults[0].type != "extra_forbidden":
        return errors.InvalidBody(**fields).refused()
    holder = _schema_at(schema, loc[:-1]) if loc[:-1] else schema
    defs = holder.get("$defs", schema.get("$defs", {}))
    branches = [defs.get(node.get("$ref", "").rpartition("/")[2], node) for node in holder.get("anyOf", [holder])]
    return errors.UnknownField(
        **fields,
        field=".".join(str(part) for part in loc),
        accepts=[name for branch in branches for name in branch.get("properties", {})],
        client_stale=_stale(),
    ).refused()


def _schema_at(schema: dict[str, Any], loc: tuple[int | str, ...]) -> dict[str, Any]:
    """The schema of the value at `loc`, or of the deepest field above it the schema names (the whole body for a key
    it does not take); it carries the `$defs` its references need."""
    defs = schema.get("$defs", {})

    def resolved(node: dict[str, Any]) -> dict[str, Any]:
        return defs.get(node.get("$ref", "").rpartition("/")[2], node)

    def child(node: dict[str, Any], part: int | str) -> dict[str, Any] | None:
        branches = [resolved(branch) for branch in node.get("anyOf", [node])]
        found = (
            branch.get("items") if isinstance(part, int) else branch.get("properties", {}).get(part)
            for branch in branches
        )
        return next((step for step in found if step is not None), None)

    node = schema
    for part in loc:
        if (step := child(resolved(node), part)) is None:
            break
        node = step
    node = resolved(node)
    return {**node, "$defs": defs} if node is not schema and "$ref" in json.dumps(node) else node


def with_request[R: BaseModel, **P, T](
    model: type[R], what: str, context: Callable[..., dict[str, Any]] | None = None
) -> Callable[[Callable[Concatenate[R, P], T]], Callable[Concatenate[str, bytes, P], T]]:
    """Make a handler of a parsed `model` into a write route's: `what` is refused 403 from a source outside `writers`, a body
    `model` refuses is the one 422 `invalid` words, and the handler takes the parsed request in the body's place.
    `context` reads the validation context (the board's task `keys`) from the handler's own arguments."""

    def decorate(handler: Callable[Concatenate[R, P], T]) -> Callable[Concatenate[str, bytes, P], T]:
        @functools.wraps(handler)
        def parsed(source: str, raw: bytes, *args: P.args, **kwargs: P.kwargs) -> T:
            if not may_write(source):
                raise source_refusal(what, source)
            try:
                read = context(*args, **kwargs) if context is not None else None
                request = model.model_validate_json(raw, strict=True, context=read)
            except ValidationError as error:
                raise invalid(error, model) from error
            write_steps.step("parse")
            return handler(signed(request), *args, **kwargs)

        return parsed

    return decorate


def write_refusal(origin: str | None, host: str | None, content_type: str | None) -> Refusal | None:
    """The refusal of a write that may have been sent by another web page, or None when it may go on.

    A page the operator opens reaches this server from the operator's own address, so the source check alone lets it
    write. A browser names the page's origin on a cross-site write, so an `origin` that is not this server's own (`host`
    is the `Host` header it was sent to) is 403, and `null` with it. A write must also say it is JSON: a form or a
    `text/plain` post, the cross-site requests a browser sends without asking first, is 415. The CLI sends no origin.
    """
    if origin is not None and (not (netloc := urlsplit(origin).netloc) or netloc != host):
        return ForeignOrigin().refused()
    if (content_type or "").partition(";")[0].strip().lower() != "application/json":
        return UnsupportedMedia().refused()
    return None


class Who(NamedTuple):
    """Who makes a write: its actor, and the session and harness it names, each empty when it names none."""

    actor: str
    session: str
    harness: str

    @property
    def created_by(self) -> str:
        """The session a lane request and a close comment name: `<harness>:<session>`, or `anonymous` with none."""
        return writer_name(self.session, self.harness) or ANONYMOUS

    @property
    def writer(self) -> str:
        """Who a task row names as its creator or last writer: the operator, an agent's session or a workflow."""
        if self.actor == OPERATOR:
            return OPERATOR
        return self.created_by if self.session or self.actor == AGENT else self.actor


#: The actor of a session's comment that records a person's words: an agent's, so a key keeps it.
_QUOTED = "quoted-by-agent"


def signed[R: BaseModel](request: R) -> R:
    """`request` naming the writer its HTTP request is: a key's session whatever the body declares, and the operator for
    a write with no key whose body and header declare no one."""
    if isinstance(items := getattr(request, "requests", None), list):
        return request.model_copy(update={"requests": [signed(item) for item in items]})
    key = agent_writer()
    harness, _, session = (key or "").rpartition(":")
    named: dict[str, Any] = {"session": session} if session else {}
    if session and harness:
        named["harness"] = Harness(harness)
    if isinstance(request, TaskTakeRequestV1 | TaskLinkRequestV1):  # the session that asks, and no actor
        return request.model_copy(update=named)
    if not isinstance(request, _Writer | TaskStartRequest):
        return request
    if key is None:
        declared = (request.actor, request.session, getattr(request, "harness", None))
        # a start's `harness` is the one to launch, which says nothing of who asks
        if isinstance(request, TaskStartRequest):
            declared = declared[:2]
        return request if any(declared) or writer() != OPERATOR else request.model_copy(update={"actor": OPERATOR})
    if isinstance(request, TaskStartRequest):
        named.pop("harness", None)
    named["actor"] = _QUOTED if request.actor == _QUOTED else AGENT
    return request.model_copy(update=named)


def who_of(request: _Writer) -> Who:
    """Who `request` names as its writer.

    A write that names no actor is an agent's when it names a session or the cloud harness, else anonymous. `signed`
    has already named the operator for an HTTP request that declares no one.
    """
    session = (request.session or "").strip()
    harness = (request.harness or "").strip()
    agent = writer_name(session, harness)  # "" but for a session, or the cloud harness, which has none
    who = Who((request.actor or (AGENT if agent else ANONYMOUS)).strip(), session, harness)
    name_writer(who.writer if request.actor or agent else "")
    return who


def is_holder(task_row: Mapping[str, Any], who: Who) -> bool:
    """Whether `who` is the agent session that holds `task_row`."""
    holder = task_row.get("assignee") or ""
    return who.actor == AGENT and bool(who.session) and holder == who.session


def writer_wait_refusal(answer: dict[str, Any]) -> Refusal:
    """The refusal of a wait the store's writer names in `answer`, as the caller's own check raises it."""
    code, task = answer.pop("refused"), answer.get("task")
    if code == "already_done":
        return errors.AlreadyDone(task=str(task), consequence="there is nothing to wait for").refused()
    refusals = {
        "archived": errors.Archived,
        "not_on_board": errors.NotOnBoard,
        "wait_cycle": errors.WaitCycle,
        "criterion_checked": errors.CriterionChecked,
        "no_criterion": errors.NoCriterion,
        "never_fires": errors.NeverFires,
        "needs_event_subjects": errors.NeedsEventSubjects,
        "own_pull_merge": errors.OwnPullMerge,
        "unknown_dependency": errors.UnknownDependency,
    }
    return refusals[code](**answer).refused()


def holder_refusal(feed: BoardFeed, task_row: dict, task: str, who: Who) -> Refusal | None:
    """The 409 for an agent session writing a task another session holds In Progress, naming the holder, else None.

    The operator, a workflow and a write that names no session are never refused, nor is a task nobody holds or one
    resting in another lane, where a handoff is the usual write.
    """
    holder = task_row.get("assignee") or ""
    if who.actor != AGENT or not who.session or not holder or task_row["state"] != feed.roles.meant(WORKING):
        return None
    if holder == who.session:
        return None
    return HeldByAnother(task=task, holder=holder, session=who.session).refused()


def record_written(feed: BoardFeed | None, task: str | None, who: Who, write: Callable[[], Written]) -> Written:
    """Run `write` of `task` (None: the task the write makes, named by its output) and, when it put the task in a lane,
    record that lane change with `who` as its actor, session and harness.

    The task's own recording lock is held from the write to the record, so a write of the same task waits and one of any
    other task does not: a write refused, or one that moves no lane, records nothing.
    """
    if feed is None:
        return write()
    return feed.record_write(task, (who.actor, who.session, who.harness), write)
