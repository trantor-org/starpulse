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
from collections.abc import Callable, Generator, Iterable, Mapping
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
    _Writer,
)
from starpulse.contracts.writer import name_writer, writer_name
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
#: `/api/v1` policy write against its `etag` or a free name, among the writes that hold it.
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
    if (agent := feed.held(task, lean=lean)) is None and feed.wait_replayed(REPLAY_WAIT_S):
        feed.repin()  # a miss a write holds is one the replay may have since placed
        agent = feed.held(task, lean=lean)
    return agent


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
    return None if held is None or (held["archived"] and held["state"] != feed.roles.done) else held


def checked[M: BaseModel](model: type[M], validate: Callable[[], M]) -> M:
    """What `validate` reads as the `model` a route takes; raises its 422 `Refusal`."""
    try:
        return validate()
    except ValidationError as error:
        raise invalid(error, model) from error


def batched[Op](ops: Iterable[Op], applied: Callable[[Op], BaseModel]) -> list[Any]:
    """What `applied` answers each of `ops` with, in order: an op refused answers its refusal and the rest still apply."""
    results: list[Any] = []  # `refused.model` is typed `ApiError`; the batch's response model validates each item
    for op in ops:
        try:
            results.append(applied(op))
        except Refusal as refused:
            results.append(refused.model)
    return results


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


def current_base(ident: str, base: Mapping[str, Any], held: Mapping[str, Any], fields: Iterable[str]) -> None:
    """Raise the 409 naming each of the patched `fields` whose `base` is no longer what `ident` has in `held`."""
    if stale := [name for name in fields if base[name] != held.get(name)]:
        raise StaleEdit(ident=ident, stale=stale, current={name: held.get(name) for name in stale}).refused()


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


def invalid(error: ValidationError, model: type[BaseModel]) -> Refusal:
    """The 422 for a body its request model refuses: every fault under `detail`, a key the route does not take before any
    other, with the model's name and the JSON schema a valid value of the first fault's field meets (none for a fault in
    no field: the whole request's schema would answer nothing it asked). A key the route does not take is an
    `UnknownField` naming the keys its place accepts, and the client as stale when it is on another commit."""
    faults = sorted(errors.FieldFault.listed(error), key=lambda fault: fault.type != "extra_forbidden")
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
            return handler(request, *args, **kwargs)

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


def who_of(request: _Writer) -> Who:
    """Who `request` names as its writer.

    A write that names no actor is an agent's when it names a session and anonymous when it names none: never the
    operator, whom only the page names.
    """
    session = (request.session or "").strip()
    who = Who((request.actor or (AGENT if session else ANONYMOUS)).strip(), session, (request.harness or "").strip())
    name_writer(who.writer if request.actor or session else "")
    return who


def is_holder(agent: dict, who: Who) -> bool:
    """Whether `who` is the agent session that holds `agent`."""
    holder = agent.get("assignee") or ""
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
        "unknown_dependency": errors.UnknownDependency,
    }
    return refusals[code](**answer).refused()


def holder_refusal(feed: BoardFeed, agent: dict, task: str, who: Who) -> Refusal | None:
    """The 409 for an agent session writing a task another session holds In Progress, naming the holder, else None.

    The operator, a workflow and a write that names no session are never refused, nor is a task nobody holds or one
    resting in another lane, where a handoff is the usual write.
    """
    holder = agent.get("assignee") or ""
    if who.actor != AGENT or not who.session or not holder or agent["state"] != feed.roles.working:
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
