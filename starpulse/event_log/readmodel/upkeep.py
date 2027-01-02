"""The named write of the store's upkeep that deletes many of the read model's rows: what the retention prune deletes.
Its twin is in `writer/program/src/upkeep.rs`."""

from typing import Any, ClassVar

from pydantic import field_serializer
from sqlalchemy import Connection, case, delete, exists, func, or_, select, text, update

from starpulse.contracts.values.state_values import Role
from starpulse.event_log.log import changes
from starpulse.event_log.readmodel.queries import state_named
from starpulse.event_log.readmodel.rows import raise_counters
from starpulse.event_log.readmodel.tables import lanes, tasks
from starpulse.event_log.schema.tables import documents, milestones, pull_requests, stored, task_links
from starpulse.event_log.store.board_tables import machine_states
from starpulse.event_log.writer.writes import Write

__all__ = ["PRUNE_BATCH", "Prune"]

#: `{tasks: [id, ...]}`: the retention prune deleted these tasks.
STREAM = "task:pruned"
#: The tasks one write deletes, so a writer waits on the prune only that long.
PRUNE_BATCH = 200
#: No unmet wait names the milestone: a save releases such a wait's row only while the milestone says when it closed.
#: Fixed SQL, as the partial index serves only a literal type.
_UNWAITED = text(
    "NOT EXISTS (SELECT 1 FROM task_relations AS w WHERE w.type = 'DEPENDS_ON_MILESTONE' "
    "AND lower(w.entry ->> 'subject') = lower(milestones.\"key\") AND NOT coalesce(w.entry ->> 'met', 0))"
)


class Prune(Write):
    """Delete up to `PRUNE_BATCH` tasks that entered the lane `done`, or an archive's final state, before
    `entered_before`, and once no more are left each pull request closed before `closed_before` that no task links and
    up to `PRUNE_BATCH` milestones that hold no task, are named by no unmet wait and closed, or were archived, before
    `entered_before`; an archived one with neither time counts from its last write. Answers the `tasks` and `pulls` deleted, the keys of the
    `milestones` and the `paths` of the docs those tasks and milestones owned."""

    name: ClassVar[str] = "prune"
    done: str
    entered_before: float
    closed_before: str

    @field_serializer("entered_before", when_used="json")
    def _moment(self, entered_before: float) -> str:
        return stored(entered_before)

    def apply(self, db: Connection) -> dict[str, Any]:
        archived = lanes.c.state_id.in_(select(machine_states.c.id).where(machine_states.c.role == Role.FINAL))
        gone = or_(lanes.c.state_id == state_named(self.done), archived)
        entered = tasks.c.entered_on < self.entered_before
        laned = tasks.join(lanes, lanes.c.task_id == tasks.c.uuid)
        chosen = select(tasks.c.uuid.label("uuid")).select_from(laned).where(gone, entered).limit(PRUNE_BATCH)
        uuids = db.execute(chosen).scalars().all()
        paths = db.execute(select(documents.c.path).where(documents.c.task_id.in_(uuids))).scalars().all()
        newest = db.execute(select(func.max(tasks.c.seq))).scalar()
        db.execute(delete(tasks).where(tasks.c.uuid.in_(uuids)))
        if uuids:
            # A follower's cursor is the newest sequence, so a row keeps it and the next write lands above.
            last = select(tasks.c.uuid).order_by(tasks.c.seq.desc()).limit(1).scalar_subquery()
            db.execute(update(tasks).where(tasks.c.uuid == last, tasks.c.seq < newest).values(seq=newest))
            changes.raise_change(db, STREAM, {"tasks": list(uuids)})
        pulls, keys, specs = 0, [], []
        if len(uuids) < PRUNE_BATCH:
            linked = exists().where(task_links.c.pull_request_id == pull_requests.c.id)
            closed = pull_requests.c.state.in_(("MERGED", "CLOSED")), pull_requests.c.updated_on < self.closed_before
            pulls = db.execute(delete(pull_requests).where(*closed, ~linked)).rowcount
            keys, specs = self._drop_milestones(db)
        return {"tasks": len(uuids), "pulls": pulls, "milestones": keys, "paths": [*paths, *specs]}

    def _drop_milestones(self, db: Connection) -> tuple[list[str], list[str]]:
        archived_at = func.coalesce(milestones.c.archived_on, milestones.c.closed_on, milestones.c.at)
        ended = case((milestones.c.archived, archived_at), else_=milestones.c.closed_on)
        held = exists().where(tasks.c.milestone_id == milestones.c.id)
        chosen = select(milestones.c.id, milestones.c.key).where(~held, _UNWAITED, ended < self.entered_before)
        chosen = chosen.limit(PRUNE_BATCH)
        rows = db.execute(chosen).all()
        ids, keys = [row.id for row in rows], [row.key for row in rows]
        specs = db.execute(select(documents.c.path).where(documents.c.milestone_id.in_(ids))).scalars().all()
        raise_counters(db, keys)  # a deleted key is not issued again, as a task's is not
        db.execute(delete(milestones).where(milestones.c.id.in_(ids)))
        return keys, list(specs)
