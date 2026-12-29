"""A task's pull request links: the task actor stores one only on the request of the session that holds the task."""

import logging
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, NamedTuple

from pydantic import ValidationError

from starpulse.board.adapters.task_links import DeliveredElsewhere, StoredLink, TaskLinks
from starpulse.board.model.board_feed import BoardFeed
from starpulse.contracts.api.dto.errors import InvalidBody, LinkUnconfirmed, NoTaskActor
from starpulse.contracts.api.dto.requests import LinkAsk
from starpulse.contracts.api.dto.v1_tasks import TaskLinkAnswerV1, TaskLinkRequestV1
from starpulse.contracts.events.adapter_records import ChangeRef
from starpulse.contracts.values.pull_values import ProposalState, TaskLinkRole
from starpulse.contracts.values.store_values import LinkRole
from starpulse.event_log.asks import link_events
from starpulse.event_log.readmodel.read_model import ReadModel
from starpulse.pulls.ports.forge import Changes, PullMissing, StandingReads
from starpulse.views.application.commands.guard import EDIT_LOCK, held_fields, held_task, not_held, with_request
lazy from starpulse.sessions.identity import conversation

if TYPE_CHECKING:  # annotation only: the pull store opens the database stack, and moves imports the scheduler
    from starpulse.event_log.writer.writes import PutTaskLink
    from starpulse.pulls.adapters.outbound.pulls import StoredPulls
    from starpulse.views.application.commands.moves import Live

logger = logging.getLogger(__name__)

#: The forge adapters by instance name: the one place a URL turns into a change reference and back.
type Forges = Mapping[str, Changes]
#: Makes a link's write with the answer for the link (its fields) in one; None leaves the write to be made.
type Beside = Callable[[PutTaskLink, dict[str, Any]], Mapping[str, Any] | None]
#: `Beside` of an answer named whole: the write, then the answer's event, task key and data.
type Answering = Callable[[PutTaskLink, str, str, dict[str, Any]], Mapping[str, Any] | None]


def _text(ref: ChangeRef) -> str:
    return f"change:{ref.adapter}:{ref.id}"


def _change(ref: str, forges: Forges) -> ChangeRef | str:
    """The change `ref` names, or why it names none a configured forge owns."""
    kind, _, rest = ref.partition(":")
    instance, _, identity = rest.partition(":")
    if kind != "change":
        return f"{ref!r} is a {kind} reference, and only a change (a pull request) is linked"
    if (forge := forges.get(instance)) is None:
        return f"{ref!r} names the {instance!r} adapter, and the configured ones are {', '.join(forges)}"
    named = ChangeRef(adapter=instance, id=identity)
    try:
        forge.change_url(named)
    except ValueError as error:
        return str(error)
    return named


def _target(request: LinkAsk, forges: Forges) -> ChangeRef:
    if request.ref is not None:
        named = _change(request.ref, forges)
        if not isinstance(named, ChangeRef):
            raise LinkRefused("unknown-adapter", {"error": named})
        return named
    assert request.url is not None
    reasons: list[str] = []
    for forge in forges.values():
        try:
            return forge.change_ref(request.url)
        except ValueError as error:
            reasons.append(str(error))
    raise LinkRefused("unrecognised-url", {"error": "; ".join(reasons), "url": request.url, "adapters": list(forges)})


def _stored(named: ChangeRef, pulls: StoredPulls) -> dict[str, Any] | None:
    repo, _, number = named.id.rpartition(":")
    return pulls.cited([(repo, int(number))]).get((repo, int(number)))


def _require_open(named: ChangeRef, ref: str, pulls: StoredPulls, reads: StandingReads, role: LinkRole) -> None:
    """Raise `LinkRefused` for a pull request that is missing, or merged and asked for as `delivers`: another task's
    merged one is cited, for this task's `PR_MERGED` criterion to count. The store (webhook deliveries of a linked pull
    request) answers, and the forge is read once only for one the store lacks, as every pull request is before a task
    links it."""
    repo, _, number = named.id.rpartition(":")
    if record := _stored(named, pulls):
        merged = record["state"] == "MERGED"
    else:
        try:
            merged = reads.standing(repo, int(number)).state == ProposalState.MERGED
        except PullMissing:
            raise LinkRefused(
                "pull-missing", {"error": f"{ref} is a pull request GitHub does not know", "ref": ref}
            ) from None
        except OSError as error:
            raise LinkRefused(
                "pull-unreadable", {"error": f"{ref} could not be read from GitHub: {error}", "ref": ref}
            ) from None
    if merged and role == TaskLinkRole.DELIVERS:
        raise LinkRefused(
            "pull-merged", {"error": f"{ref} is already merged: only an unmerged pull request is linked", "ref": ref}
        )


def _head_branch(named: ChangeRef, pulls: StoredPulls, reads: StandingReads) -> str:
    """The head branch of the pull request `named`, from the store, else read from the forge; empty when neither says."""
    repo, _, number = named.id.rpartition(":")
    if (record := _stored(named, pulls)) and (branch := record["verdict"]["branch"]):
        return str(branch)
    try:
        return reads.standing(repo, int(number)).head_branch
    except OSError:
        return ""


def _link(link: StoredLink, handle: str, forges: Forges) -> dict[str, Any]:
    _, _, rest = link.ref.partition(":")
    instance, _, identity = rest.partition(":")
    forge = forges.get(instance)
    return {
        "task": link.task,
        "handle": handle,
        "role": link.role,
        "ref": link.ref,
        "url": None if forge is None else forge.change_url(ChangeRef(adapter=instance, id=identity)),
        "requestedBy": link.requested_by,
        "at": datetime.fromtimestamp(link.at, UTC).isoformat(),
    }


def _require_holder(feed: BoardFeed, handle: str, session: str, harness: str) -> None:
    """Raises `LinkRefused` for a session that does not hold `handle`."""
    if (task_row := held_fields(feed, handle)) is None:  # the holder alone: no card is built or move judged
        raise LinkRefused("unknown-task", not_held(feed, handle).model.model_dump(by_alias=True, exclude_unset=True))
    holder = str(task_row.get("assignee") or "")
    if holder and holder == session:
        return
    named = holder or None
    body = {
        "error": f"{handle} is held by {named}, not by this session ({session}): only its holder links it"
        if named
        else f"{handle} is held by no session: only its holder links it",
        "session": f"session:{harness}:{session}",
        "holder": None if named is None else f"session:{harness}:{named}",
    }
    raise LinkRefused("not-holder", body)


class LinkRefused(Exception):
    """A link ask the task actor refused: its `reason` (a `link-refused` event's) and `body`, an `error` and the fields that detail it."""

    def __init__(self, reason: str, body: dict[str, Any]) -> None:
        super().__init__(body["error"])
        self.reason, self.body = reason, body


class _Named(NamedTuple):
    uuid: str
    handle: str


def _task(tasks: ReadModel, token: str) -> _Named:
    """The UUID and handle of the task `token` names; raises `LinkRefused` for none or for one with no UUID."""
    if (found := tasks.stub(token)) is None:
        raise LinkRefused("unknown-task", {"error": f"{token} is not on the board"})
    handle = str(found["id"])
    if not (uuid := str(found["uuid"])):
        raise LinkRefused("unknown-task", {"error": f"{handle} has no UUID yet: a link is keyed by it"})
    return _Named(uuid, handle)


def _release(
    owner: str,
    asker: str,
    named: ChangeRef,
    who: str,
    feed: BoardFeed,
    tasks: ReadModel,
    links: TaskLinks,
    pulls: StoredPulls,
    reads: StandingReads,
    live: Live,
    relink: Callable[[str], None],
) -> bool:
    """Whether the `delivers` link of `named` was taken off the task of UUID `owner` for the task `asker`: only when the
    pull request's head branch names `asker` and no running session holds the owner, which so cannot remove it itself."""
    if (found := tasks.task(owner)) is None or (keys := feed.keys) is None:
        return False
    handle = str(found["id"])
    holder = str((held_task(feed, handle, lean=True) or {}).get("assignee") or "")
    if holder and any(map(live, conversation(holder, feed.continuation(handle)))):
        return False
    if keys.for_branch(_head_branch(named, pulls, reads)) != keys.canonical(asker):
        return False
    if links.remove(owner, TaskLinkRole.DELIVERS, _text(named), who) is not None:
        logger.info("%s's delivers link of %s moves to %s, asked by %s", handle, _text(named), asker, who)
        relink(handle)
    return True


def write_link(
    request: LinkAsk,
    token: str,
    feed: BoardFeed,
    tasks: ReadModel,
    links: TaskLinks,
    pulls: StoredPulls,
    forges: Forges,
    reads: StandingReads,
    live: Live,
    relink: Callable[[str], None],
    beside: Beside | None = None,
) -> dict[str, Any]:
    """The link `request` asks for the task `token` names, written now or already stored; raises `LinkRefused`.
    `beside` may make the write with its answer in one (`TaskLinks.put`)."""
    with tasks.pinned():  # the reads share one connection: on a busy host each checkout waits for the interpreter
        uuid, handle = _task(tasks, token)
        named = _target(request, forges)
        ref, who = _text(named), f"session:{request.harness}:{request.session}"
        answered = None if beside is None else (lambda write, made: beside(write, _link(made, handle, forges)))
        try:
            with EDIT_LOCK, feed.recording_of(handle):
                _require_holder(feed, handle, request.session, request.harness)
                _require_open(named, ref, pulls, reads, request.role)
                try:
                    link, written = links.put(uuid, request.role, ref, who, answered)
                except DeliveredElsewhere as other:
                    if not _release(other.task, handle, named, who, feed, tasks, links, pulls, reads, live, relink):
                        raise
                    link, written = links.put(uuid, request.role, ref, who, answered)
        except DeliveredElsewhere as other:
            owner = tasks.task(other.task)
            body = {
                "error": f"{ref} already delivers another task",
                "ref": ref,
                "task": other.task,
                "handle": str(owner["id"]) if owner is not None else other.task,
            }
            raise LinkRefused("delivered-elsewhere", body) from None
        if written:
            relink(handle)
        return _link(link, handle, forges)


def remove_link(
    request: LinkAsk,
    token: str,
    feed: BoardFeed,
    tasks: ReadModel,
    links: TaskLinks,
    forges: Forges,
    relink: Callable[[str], None],
) -> dict[str, Any]:
    """Remove the link `request` names from the task `token` names, as its holder asked; raises `LinkRefused`."""
    uuid, handle = _task(tasks, token)
    ref, who = _text(_target(request, forges)), f"session:{request.harness}:{request.session}"
    with feed.recording_of(handle):
        _require_holder(feed, handle, request.session, request.harness)
        removed = links.remove(uuid, request.role, ref, who)
    if removed is None:
        raise LinkRefused("no-such-link", {"error": f"{handle} has no {request.role} link to {ref}", "ref": ref})
    relink(handle)
    return _link(removed, handle, forges)


def answer_link(
    ask: Mapping[str, Any],
    feed: BoardFeed,
    tasks: ReadModel,
    links: TaskLinks,
    pulls: StoredPulls,
    forges: Forges,
    reads: StandingReads,
    live: Live,
    relink: Callable[[str], None],
    beside: Answering | None = None,
) -> tuple[str, str, dict[str, Any]]:
    """The answer to the link ask `ask` (a `link-requested` entry's fields): the event it is published as, the task key it
    is published under and its data, naming the `request`. `relink` takes each task whose links changed, for
    the caller to tell the feed (`BoardFeed.relinked`). `beside` takes the link's write with its `link-written` answer,
    to make both in one, and answers None to leave the write to be made here."""
    token = str(ask["task"])
    try:
        request = LinkAsk.model_validate(
            {key: ask[key] for key in ("role", "ref", "url", "session", "harness") if key in ask}
        )
        if ask.get("event") == link_events.UNREQUESTED:
            link = remove_link(request, token, feed, tasks, links, forges, relink)
            return link_events.REMOVED, link["handle"], {**link, "request": ask["request"]}

        def written(write: PutTaskLink, link: dict[str, Any]) -> Mapping[str, Any] | None:
            assert beside is not None
            return beside(write, link_events.WRITTEN, link["handle"], {**link, "request": ask["request"]})

        answering = None if beside is None else written
        link = write_link(request, token, feed, tasks, links, pulls, forges, reads, live, relink, answering)
    except (LinkRefused, ValidationError) as fault:
        refused = (
            fault
            if isinstance(fault, LinkRefused)
            else LinkRefused("invalid-request", InvalidBody.of(fault).model_dump(by_alias=True, exclude_unset=True))
        )
        found = tasks.task(token)
        detail = {key: value for key, value in refused.body.items() if key != "error"}
        data = {
            "request": ask["request"],
            "task": str(found["uuid"]) if found is not None and found["uuid"] else None,
            "reason": refused.reason,
            "error": refused.body["error"],
            "detail": detail or None,
        }
        return "link-refused", str(found["id"]) if found is not None else token, data
    return "link-written", link["handle"], {**link, "request": ask["request"]}


@with_request(TaskLinkRequestV1, "Linking a pull request to a task")
def ask_link_v1(
    request: TaskLinkRequestV1,
    token: str,
    ask: Callable[[Mapping[str, Any], str], tuple[str, dict[str, Any]] | None] | None,
    event: str,
) -> TaskLinkAnswerV1:
    """Hand the task actor the link ask of type `event` for the task `token` names, and return what it did."""
    if ask is None:
        raise NoTaskActor().refused()
    if (answer := ask({"task": token, **request.model_dump()}, event)) is None:
        raise LinkUnconfirmed(task=token).refused()
    made, told = answer
    written = made != link_events.REFUSED
    return TaskLinkAnswerV1(written=written, reason=told.get("reason"), error=told.get("error"))
