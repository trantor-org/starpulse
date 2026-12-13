"""A task's links, to pull requests and the other things a ref names: each a row of `task_links`, keyed by the task's UUID
so a rename of the task's key moves none. Only the task actor writes one: on the request of the session that holds the task,
for a pull request whose branch or title names it, for its holder's session, and for the refs an incident it owns cites. A
row is its own version: a link already stored is returned unwritten, and one already removed is answered as none, so no
write is lost.
"""

import logging
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from sqlalchemy import Connection, Engine, delete, insert, select
from sqlalchemy.exc import IntegrityError

from starpulse.event_log.pull_links import pull_id
from starpulse.event_log.readmodel.read_model import ReadModel
from starpulse.event_log.tables import task_links

__all__ = ["DeliveredElsewhere", "StoredLink", "TaskLinks", "cite_by_ref", "deliver_by_branch", "hold_by_link"]

WRITER = "task-actor"
HOLDS = "holds"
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

    def put(self, task: str, role: str, ref: str, requested_by: str) -> tuple[StoredLink, bool]:
        """Store `ref` as a `role` link of the task with UUID `task`: the link and whether this call wrote it.

        A link already stored, also by a request racing this one, is returned unwritten. A `delivers` link of a pull request another task delivers raises
        `DeliveredElsewhere`, also when two requests race for it and the store's unique index refuses the second."""
        try:
            return self._put(task, role, ref, requested_by)
        except IntegrityError:
            if role == "delivers" and (other := self.delivering(ref)) not in (None, task):
                raise DeliveredElsewhere(other) from None
            with self._engine.connect() as db:
                if (row := _row(db, task, role, ref)) is not None:  # a racing request stored it first
                    return row, False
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
            at, written = time.time(), uuid.uuid4().hex
            db.execute(
                insert(task_links).values(
                    task_id=task,
                    role=role,
                    ref=ref,
                    requested_by=requested_by,
                    at=at,
                    event_id=written,
                    pull_request_id=pull_id(ref),
                )
            )
            return StoredLink(task, role, ref, requested_by, at, written), True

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


def cite_by_ref(links: TaskLinks, relinked: Callable[[str], None]) -> Callable[[str, str, Sequence[str]], None]:
    """The task actor's `cite` seam: store each of `refs` the task `name`, of UUID `uuid`, lacks as a `cites` link of it,
    and tell `relinked` when one was written."""

    def cite(name: str, uuid: str, refs: Sequence[str]) -> None:
        wrote = False
        for ref in refs:
            wrote = links.put(uuid, "cites", ref, WRITER)[1] or wrote
        if wrote:
            relinked(name)

    return cite


def hold_by_link(
    links: TaskLinks, tasks: ReadModel, session_ref: Callable[[str], str]
) -> Callable[[str, str | None], None]:
    """The task actor's `hold` seam: store the session holding the task `name` as its one `holds` link, replacing any
    other, or remove it when the session is None. `session_ref` names the holder as a link ref, a ValueError when it
    has no session UUID. A task with no UUID or a holder with no ref is logged and skipped:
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
        for link in links.of(uuid, HOLDS):
            if link.ref != wanted:
                links.remove(uuid, HOLDS, link.ref, WRITER)
        if wanted:
            links.put(uuid, HOLDS, wanted, WRITER)

    return hold


def deliver_by_branch(
    links: TaskLinks, tasks: ReadModel, ref_of: Callable[[str], str], relinked: Callable[[str], None]
) -> Callable[[str, str], None]:
    """The task actor's `link` seam: store the pull request at `url` as a `delivers` link of the task `name`, which the
    pull request's branch names, and tell `relinked`. A task with no UUID or a pull request another task delivers is
    logged and skipped."""

    def link(name: str, url: str) -> None:
        if not (uuid := str((tasks.task(name) or {}).get("uuid") or "")):
            logger.warning("no delivers link for %s: the task has no uuid", name)
            return
        try:
            if links.put(uuid, "delivers", ref_of(url), WRITER)[1]:
                relinked(name)
        except (DeliveredElsewhere, ValueError) as error:
            logger.warning("no delivers link of %s for %s: %s", url, name, error)

    return link
