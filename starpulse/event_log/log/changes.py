"""The streams of changes to the facts the task actor waits on, each entry inserted by the write that made the change.

The actor reads them as the durable consumer `readers.TASK_ACTOR`, so a change made while it is down is delivered to it
once it starts.
"""

import uuid
from collections.abc import Mapping
from typing import Any

lazy from sqlalchemy import Connection

__all__ = ["CHECKS", "POLICY", "PULLS", "TASKS", "raise_change"]

#: `{task, writer, fields, version}`: a task's row was written, by the part `writer` names, changing `fields` and
#: leaving the row at `version` (`EventStore`).
TASKS = "task:changes"
#: `{pulls: [[repo, number], ...]}`: one save changed these stored pull request records.
PULLS = "pulls:changes"
#: A policy was written or retired.
POLICY = "policy:changes"
#: A checks run on main finished.
CHECKS = "checks:main"


def raise_change(db: Connection, stream: str, fields: Mapping[str, Any]) -> None:
    """Insert the entry of one change on `stream` in `db`'s transaction, so it lands with the change or not at all."""
    from starpulse.event_log.log.event_log import queue_event  # the log imports the stores that raise changes

    queue_event(db, stream, fields, f"{stream}:{uuid.uuid4().hex}")
