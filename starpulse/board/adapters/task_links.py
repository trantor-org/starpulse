"""A task's links, to pull requests and the other things a ref names: each stored with its `link-written` event, keyed by the task's UUID.

A link is a row of `task_links` and an event on the `task-link` stream of the same UUID, committed in one transaction, so
a rename of the task's key moves neither. Only the task actor writes one: on the request of the session that holds the task,
for a pull request whose branch or title names it, for its holder's session, and for the refs an incident it owns cites.
"""

import contextlib
import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from sqlalchemy import Connection, Engine, delete, insert, select
from sqlalchemy.exc import IntegrityError

from starpulse.event_log.pull_links import pull_id
from starpulse.event_log.readmodel.read_model import ReadModel
from starpulse.event_log.store import EventStore, NewEvent, StaleVersion
from starpulse.event_log.tables import task_links

__all__ = ["DeliveredElsewhere", "StoredLink", "TaskLinks", "cite_by_ref", "deliver_by_branch", "hold_by_link"]

KIND = "task-link"
WRITER = "task-actor"
HOLDS = "holds"
STREAM_TRIES = 3
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class StoredLink:
    task: str
    role: str
    ref: str
    requested_by: str
    at: float
    event: str


class DeliveredElsewhere(Exception):
    """The pull request already delivers another task, named by its UUID."""

    def __init__(self, task: str) -> None:
        super().__init__(task)
        self.task = task


class TaskLinks:
    def __init__(self, engine: Engine) -> None:
        self._engine = engine
        self._events = EventStore(engine)

    def put(self, task: str, role: str, ref: str, requested_by: str) -> tuple[StoredLink, bool]:
        """Store `ref` as a `role` link of the task with UUID `task`: the link and whether this call wrote it.

        A link already stored is returned unwritten. A `delivers` link of a pull request another task delivers raises
        `DeliveredElsewhere`, also when two requests race for it and the store's unique index refuses the second;
        `StaleVersion` is raised when the stream moved, and the caller sends again."""
        try:
            return self._put(task, role, ref, requested_by)
        except IntegrityError:
            if role == "delivers" and (other := self.delivering(ref)) not in (None, task):
                raise DeliveredElsewhere(other) from None
            raise

    def _put(self, task: str, role: str, ref: str, requested_by: str) -> tuple[StoredLink, bool]:
        with self._engine.begin() as db:
            if (row := _row(db, task, role, ref)) is not None:
                return row, False
            if role == "delivers":
                other = db.execute(
                    select(task_links.c.task_id).where(task_links.c.ref == ref, task_links.c.role == role)
                ).scalar()
                if other is not None:
                    raise DeliveredElsewhere(other)
            payload = {"role": role, "ref": ref, "requestedBy": requested_by}
            stored = self._events.append(
                KIND,
                task,
                self._events.head_in(db, KIND, task),
                [NewEvent("link-written", payload, requested_by, WRITER)],
                connection=db,
            )[0]
            db.execute(
                insert(task_links).values(
                    task_id=task,
                    role=role,
                    ref=ref,
                    requested_by=requested_by,
                    at=stored.at,
                    event_id=stored.event_id,
                    pull_request_id=pull_id(ref),
                )
            )
            return StoredLink(task, role, ref, requested_by, stored.at, stored.event_id), True

    def of(self, task: str, role: str) -> list[StoredLink]:
        """The task's links of `role`, oldest first."""
        with self._engine.connect() as db:
            rows = db.execute(
                select(task_links)
                .where(task_links.c.task_id == task, task_links.c.role == role)
                .order_by(task_links.c.at)
            )
        return [StoredLink(r.task_id, r.role, r.ref, r.requested_by, r.at, r.event_id) for r in rows]

    def delivering(self, ref: str) -> str | None:
        """The UUID of the one task that delivers `ref`, or None."""
        query = select(task_links.c.task_id).where(task_links.c.ref == ref, task_links.c.role == "delivers")
        with self._engine.connect() as db:
            return db.execute(query).scalar()

    def remove(self, task: str, role: str, ref: str, requested_by: str) -> StoredLink | None:
        """Remove the link and answer it as it was, or None when the task has no such link."""
        with self._engine.begin() as db:
            if (row := _row(db, task, role, ref)) is None:
                return None
            payload = {"role": role, "ref": ref, "requestedBy": requested_by}
            self._events.append(
                KIND,
                task,
                self._events.head_in(db, KIND, task),
                [NewEvent("link-removed", payload, requested_by, WRITER)],
                connection=db,
            )
            db.execute(
                delete(task_links).where(
                    task_links.c.task_id == task, task_links.c.role == role, task_links.c.ref == ref
                )
            )
            return row


def _row(db: Connection, task: str, role: str, ref: str) -> StoredLink | None:
    found = db.execute(
        select(task_links).where(task_links.c.task_id == task, task_links.c.role == role, task_links.c.ref == ref)
    ).one_or_none()
    return (
        None
        if found is None
        else StoredLink(found.task_id, found.role, found.ref, found.requested_by, found.at, found.event_id)
    )


def _put(links: TaskLinks, uuid: str, role: str, ref: str) -> bool:
    """Whether this call wrote the link, sending again while a write moves the task's stream first: `put` reads the new
    head each time, and the last `StaleVersion` is raised."""
    for _ in range(STREAM_TRIES - 1):
        with contextlib.suppress(StaleVersion):
            return links.put(uuid, role, ref, WRITER)[1]
    return links.put(uuid, role, ref, WRITER)[1]


def cite_by_ref(links: TaskLinks, relinked: Callable[[str], None]) -> Callable[[str, str, Sequence[str]], None]:
    """The task actor's `cite` seam: store each of `refs` the task `name`, of UUID `uuid`, lacks as a `cites` link of it,
    and tell `relinked` when one was written. A stream that kept moving is logged and that ref skipped."""

    def cite(name: str, uuid: str, refs: Sequence[str]) -> None:
        wrote = False
        for ref in refs:
            try:
                wrote = _put(links, uuid, "cites", ref) or wrote
            except StaleVersion as error:
                logger.warning("no cites link of %s for %s: %s", ref, name, error)
        if wrote:
            relinked(name)

    return cite


def hold_by_link(
    links: TaskLinks, tasks: ReadModel, session_ref: Callable[[str], str]
) -> Callable[[str, str | None], None]:
    """The task actor's `hold` seam: store the session holding the task `name` as its one `holds` link, replacing any
    other, or remove it when the session is None. `session_ref` names the holder as a link ref, a ValueError when it
    has no session UUID. A task with no UUID, a holder with no ref, or a stream that moved is logged and skipped:
    the next dispatch to the same session writes the link again."""

    def hold(name: str, session: str | None) -> None:
        if not (uuid := str((tasks.task(name) or {}).get("uuid") or "")):
            logger.warning("no holds link for %s: the task has no uuid", name)
            return
        try:
            wanted = session_ref(session) if session else None
        except ValueError as error:
            logger.warning("no holds link for %s: %s", name, error)
            return
        try:
            for link in links.of(uuid, HOLDS):
                if link.ref != wanted:
                    links.remove(uuid, HOLDS, link.ref, WRITER)
            if wanted:
                links.put(uuid, HOLDS, wanted, WRITER)
        except StaleVersion:
            logger.warning("no holds link for %s: its stream moved", name)

    return hold


def deliver_by_branch(
    links: TaskLinks, tasks: ReadModel, ref_of: Callable[[str], str], relinked: Callable[[str], None]
) -> Callable[[str, str], None]:
    """The task actor's `link` seam: store the pull request at `url` as a `delivers` link of the task `name`, which the
    pull request's branch names, and tell `relinked`. A task with no UUID, a stream that kept moving through
    `STREAM_TRIES` tries or a pull request another task delivers is logged and skipped."""

    def link(name: str, url: str) -> None:
        if not (uuid := str((tasks.task(name) or {}).get("uuid") or "")):
            logger.warning("no delivers link for %s: the task has no uuid", name)
            return
        try:
            if _put(links, uuid, "delivers", ref_of(url)):
                relinked(name)
        except (StaleVersion, DeliveredElsewhere, ValueError) as error:
            logger.warning("no delivers link of %s for %s: %s", url, name, error)

    return link
