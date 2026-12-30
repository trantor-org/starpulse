"""Whether a wake ends a pause long enough to start a new session from the checkpoint the pause left."""

import time
from typing import NamedTuple

from sqlalchemy import Engine

from starpulse.event_log.readmodel import checkpoints
from starpulse.event_log.sessions import tasks as session_tasks
from starpulse.machine_engine.model.state_roles import WAITING, StateRoles

__all__ = ["Outlived", "outlived"]


class Outlived(NamedTuple):
    #: Whether the pause held a question, whose answer the new session is then given.
    asked: bool


def outlived(
    engine: Engine,
    roles: StateRoles,
    task: str,
    lane: str | None,
    earlier: session_tasks.Listed,
    limit: float,
    *,
    stopped: bool = False,
) -> Outlived | None:
    """The pause `task`, now in `lane`, wakes from when it left a checkpoint over `limit` seconds ago, else None: the
    wake then reopens `earlier`. A checkpoint is not this wake's when `earlier` was first bound after it was left, as the
    session an earlier wake started from it is, or when the task has since moved out of a lane that is no pause, or
    `earlier` has taken a turn since the pause ended. The end of a `stopped` one, whose user stopped it and which the
    actor then ended to answer it, is no turn. A `limit` of 0 reads nothing."""
    if not limit or (kept := checkpoints.newest(engine, task)) is None or time.time() - kept.at <= limit:
        return None
    if earlier.bound_on and earlier.bound_on.timestamp() > kept.at:
        return None
    pauses = {roles.meant(WAITING), roles.attention}
    if any(left not in pauses for _, left, _ in kept.moves[1:]):  # the first move is the one that paused it
        return None
    if lane not in pauses:
        ended = [at for at, left, to in kept.moves if left in pauses and to not in pauses]
        turns = (earlier.settled_on, None if stopped else earlier.ended_on)
        used = max((stamp.timestamp() for stamp in turns if stamp), default=0.0)
        if not ended or used > ended[-1]:
            return None
    return Outlived(asked=roles.attention in {lane, *(to for *_, to in kept.moves)})
