"""A task's pull request links: the task actor stores one only on the request of the session that holds the task."""

import logging
import time
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, NamedTuple

from pydantic import ValidationError

from starpulse.board.adapters.task_links import DeliveredElsewhere, StoredLink, TaskLinks
from starpulse.board.model.board_feed import BoardFeed
from starpulse.contracts.adapters import ChangeRef
from starpulse.contracts.api.dto.errors import InvalidBody
from starpulse.contracts.api.dto.requests import LinkAsk
from starpulse.event_log import link_events
from starpulse.event_log.readmodel.read_model import ReadModel
from starpulse.github.adapters.outbound.rest import GitHubError
from starpulse.pulls.adapters.outbound.github import GitHubAdapter
from starpulse.views.application.commands.guard import EDIT_LOCK, RELEASED_ASSIGNEE, held_task, not_held
lazy from starpulse.pulls.adapters.inbound.pull_deliveries import read_in
lazy from starpulse.sessions.identity import same_session

if TYPE_CHECKING:  # annotation only: the pull store opens the database stack, and moves imports the scheduler
    from starpulse.pulls.adapters.outbound.pulls import PullStore
    from starpulse.views.application.commands.moves import Live

logger = logging.getLogger(__name__)

#: The forge adapters by instance name: the one place a URL turns into a change reference and back.
type Forges = Mapping[str, GitHubAdapter]

#: One pull request's GitHub record, as `(repository, number)` reads it; raises `GitHubError`.
type ReadPull = Callable[[str, int], dict[str, Any]]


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


def _require_open(named: ChangeRef, ref: str, pulls: PullStore, read_pull: ReadPull) -> dict[str, Any] | None:
    """The GitHub read of the pull request, None when the store holds it; raises `LinkRefused` for one that is missing or
    merged. The store (webhook deliveries of a linked pull request) answers, and GitHub is read once only for one the
    store lacks, as every pull request is before a task links it."""
    repo, _, number = named.id.rpartition(":")
    pull = None
    if records := pulls.find(repo=repo, number=int(number), bodies=False):
        merged = records[0]["state"] == "MERGED"
    else:
        try:
            pull = read_pull(repo, int(number))
            merged = bool(pull.get("merged"))
        except GitHubError as error:
            if error.status != 404:
                raise LinkRefused(
                    "pull-unreadable", {"error": f"{ref} could not be read from GitHub: {error}", "ref": ref}
                ) from None
            raise LinkRefused(
                "pull-missing", {"error": f"{ref} is a pull request GitHub does not know", "ref": ref}
            ) from None
    if merged:
        raise LinkRefused(
            "pull-merged", {"error": f"{ref} is already merged: only an unmerged pull request is linked", "ref": ref}
        )
    return pull


def _head_branch(named: ChangeRef, pulls: PullStore, read_pull: ReadPull) -> str:
    """The head branch of the pull request `named`, from the store, else read from GitHub; empty when neither says."""
    repo, _, number = named.id.rpartition(":")
    if (records := pulls.find(repo=repo, number=int(number), bodies=False)) and (branch := records[0]["headRefName"]):
        return str(branch)
    try:
        return str((read_pull(repo, int(number)).get("head") or {}).get("ref") or "")
    except GitHubError:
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
    if (agent := held_task(feed, handle)) is None:
        raise LinkRefused("unknown-task", not_held(feed, handle).model.model_dump(by_alias=True, exclude_unset=True))
    holder = str(agent.get("assignee") or "")
    if holder and holder != RELEASED_ASSIGNEE and same_session(holder, session):
        return
    named = holder if holder and holder != RELEASED_ASSIGNEE else None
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
    if (found := tasks.task(token)) is None:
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
    pulls: PullStore,
    read_pull: ReadPull,
    live: Live,
) -> bool:
    """Whether the `delivers` link of `named` was taken off the task of UUID `owner` for the task `asker`: only when the
    pull request's head branch names `asker` and no running session holds the owner, which so cannot remove it itself."""
    if (found := tasks.task(owner)) is None or (keys := feed.keys) is None:
        return False
    handle = str(found["id"])
    holder = str((held_task(feed, handle, lean=True) or {}).get("assignee") or "")
    if holder and holder != RELEASED_ASSIGNEE and live(holder):
        return False
    if keys.for_branch(_head_branch(named, pulls, read_pull)) != keys.canonical(asker):
        return False
    if links.remove(owner, "delivers", _text(named), who) is not None:
        logger.info("%s's delivers link of %s moves to %s, asked by %s", handle, _text(named), asker, who)
        feed.relinked(handle)
    return True


def write_link(
    request: LinkAsk,
    token: str,
    feed: BoardFeed,
    tasks: ReadModel,
    links: TaskLinks,
    pulls: PullStore,
    forges: Forges,
    read_pull: ReadPull,
    live: Live,
) -> dict[str, Any]:
    """The link `request` asks for the task `token` names, written now or already stored; raises `LinkRefused`."""
    uuid, handle = _task(tasks, token)
    named = _target(request, forges)
    ref, who = _text(named), f"session:{request.harness}:{request.session}"
    try:
        with EDIT_LOCK:
            _require_holder(feed, handle, request.session, request.harness)
            read = _require_open(named, ref, pulls, read_pull)
            try:
                link, written = links.put(uuid, request.role, ref, who)
            except DeliveredElsewhere as other:
                if not _release(other.task, handle, named, who, feed, tasks, links, pulls, read_pull, live):
                    raise
                link, written = links.put(uuid, request.role, ref, who)
    except DeliveredElsewhere as other:
        owner = tasks.task(other.task)
        body = {
            "error": f"{ref} already delivers another task",
            "ref": ref,
            "task": other.task,
            "handle": str(owner["id"]) if owner is not None else other.task,
        }
        raise LinkRefused("delivered-elsewhere", body) from None
    # a read the store still lacks is a first attempt's, which failed after its link was stored
    if written or read is not None:
        if read is not None:  # the deliveries before the link were dropped, so this read is the pull request's state
            repo, _, number = named.id.rpartition(":")
            read_in(pulls, repo, read | {"number": int(number)}, time.time())
        feed.relinked(handle)
    return _link(link, handle, forges)


def remove_link(
    request: LinkAsk,
    token: str,
    feed: BoardFeed,
    tasks: ReadModel,
    links: TaskLinks,
    forges: Forges,
) -> dict[str, Any]:
    """Remove the link `request` names from the task `token` names, as its holder asked; raises `LinkRefused`."""
    uuid, handle = _task(tasks, token)
    ref, who = _text(_target(request, forges)), f"session:{request.harness}:{request.session}"
    with EDIT_LOCK:
        _require_holder(feed, handle, request.session, request.harness)
        removed = links.remove(uuid, request.role, ref, who)
    if removed is None:
        raise LinkRefused("no-such-link", {"error": f"{handle} has no {request.role} link to {ref}", "ref": ref})
    feed.relinked(handle)
    return _link(removed, handle, forges)


def answer_link(
    ask: Mapping[str, Any],
    feed: BoardFeed,
    tasks: ReadModel,
    links: TaskLinks,
    pulls: PullStore,
    forges: Forges,
    read_pull: ReadPull,
    live: Live,
) -> tuple[str, str, dict[str, Any]]:
    """The answer to the link ask `ask` (a `link-requested` entry's fields): the event it is published as, the task key it
    is published under and its data, naming the `request`."""
    token = str(ask["task"])
    try:
        request = LinkAsk.model_validate(
            {key: ask[key] for key in ("role", "ref", "url", "session", "harness") if key in ask}
        )
        if ask.get("event") == link_events.UNREQUESTED:
            link = remove_link(request, token, feed, tasks, links, forges)
            return link_events.REMOVED, link["handle"], {**link, "request": ask["request"]}
        link = write_link(request, token, feed, tasks, links, pulls, forges, read_pull, live)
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
