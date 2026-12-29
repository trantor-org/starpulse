"""A task's links, to pull requests and the other things a ref names: each a row of `task_links`, keyed by the task's UUID
so a rename of the task's key moves none. Only the task actor writes one: on the request of the session that holds the task,
and for the refs an incident it owns cites. A
row is its own version: a link already stored is returned unwritten, and one already removed is answered as none, so no
write is lost. The Board's Rust rules make every write, in the store's writer or here when none holds the store.
"""

import json
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import _starpulse_board
from sqlalchemy import Connection, Engine, select

from starpulse.contracts.values.pull_values import TaskLinkRole
from starpulse.event_log.database.pinned import writing
from starpulse.event_log.schema.tables import from_stored, task_links
from starpulse.event_log.writer.client import send
from starpulse.event_log.writer.writes import PutTaskLink, RemoveTaskLink

__all__ = ["DeliveredElsewhere", "StoredLink", "TaskLinks", "cite_by_ref"]

WRITER = "task-actor"


@dataclass(frozen=True)
class StoredLink:
    task: str
    role: str
    ref: str
    requested_by: str
    at: float


class DeliveredElsewhere(Exception):
    """The pull request already delivers another task, named by its UUID."""

    def __init__(self, task: str) -> None:
        super().__init__(task)
        self.task = task


class TaskLinks:
    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def put(
        self,
        task: str,
        role: str,
        ref: str,
        requested_by: str,
        answered: Callable[[PutTaskLink, StoredLink], Mapping[str, Any] | None] | None = None,
    ) -> tuple[StoredLink, bool]:
        """Store `ref` as a `role` link of the task with UUID `task`: the link and whether this call wrote it.

        A link already stored, also by a request racing this one, is returned unwritten. A `delivers` link of a pull request another task delivers raises
        `DeliveredElsewhere`. `answered` may make the write itself, with the event that answers for the link as it
        would be stored; on its None the write is made here."""
        at = time.time()
        write = PutTaskLink(task=task, role=role, ref=ref, requested_by=requested_by, at=at)
        made = answered(write, StoredLink(task, role, ref, requested_by, at)) if answered else None
        if made is None:
            made = self._saved(write, _starpulse_board.put_link)
        if "elsewhere" in made:
            raise DeliveredElsewhere(made["elsewhere"])
        held = at if made["written"] else _epoch(made["at"])
        return StoredLink(task, role, ref, made["requested_by"], held), made["written"]

    def _saved(self, write: PutTaskLink | RemoveTaskLink, rules: Callable[[Connection, str], str]) -> Any:
        """What `write` answered, made by the store's writer, or here by its `rules` when none holds the store."""
        if (sent := send(self._engine.url.database, write)) is not None:
            return sent
        with writing(self._engine) as db:
            return json.loads(rules(db, write.model_dump_json()))

    def of(self, task: str, role: str) -> list[StoredLink]:
        """The task's links of `role`, oldest first."""
        with self._engine.connect() as db:
            rows = db.execute(
                select(task_links)
                .where(task_links.c.task_id == task, task_links.c.role == role)
                .order_by(task_links.c.at)
            )
        return [StoredLink(r.task_id, r.role, r.ref, r.requested_by, r.at.timestamp()) for r in rows]

    def delivering(self, ref: str) -> str | None:
        """The UUID of the one task that delivers `ref`, or None."""
        query = select(task_links.c.task_id).where(task_links.c.ref == ref, task_links.c.role == TaskLinkRole.DELIVERS)
        with self._engine.connect() as db:
            return db.execute(query).scalar()

    def remove(self, task: str, role: str, ref: str, requested_by: str) -> StoredLink | None:
        """Remove the link and answer it as it was, or None when the task has no such link."""
        made = self._saved(RemoveTaskLink(task=task, role=role, ref=ref), _starpulse_board.remove_link)
        if not made["removed"]:
            return None
        return StoredLink(task, role, ref, made["requested_by"], _epoch(made["at"]))


def _epoch(stored: str) -> float:
    moment = from_stored(stored)
    assert moment is not None
    return moment.timestamp()


def cite_by_ref(links: TaskLinks, relinked: Callable[[str], None]) -> Callable[[str, str, Sequence[str]], None]:
    """The task actor's `cite` seam: store each of `refs` the task `name`, of UUID `uuid`, lacks as a `cites` link of it,
    and tell `relinked` when one was written."""

    def cite(name: str, uuid: str, refs: Sequence[str]) -> None:
        wrote = False
        for ref in refs:
            wrote = links.put(uuid, TaskLinkRole.CITES, ref, WRITER)[1] or wrote
        if wrote:
            relinked(name)

    return cite
