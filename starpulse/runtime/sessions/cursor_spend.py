"""Writes a Cursor turn's spend, and keeps the turn's start and end, for the hook route."""

import time
from collections.abc import Callable, Mapping
from typing import Any

from sqlalchemy import Engine

from starpulse.event_log.state import kept
from starpulse.event_log.state.bucket import Bucket
from starpulse.history.adapters.outbound import stays
from starpulse.history.adapters.outbound.session_ledger import SpentTasks

#: Each Cursor turn's start and end, by `generation_id`, kept for a later split by phase.
TURNS = "sessions.cursor.turns"


def binds(engine: Engine, state: Bucket) -> tuple[Callable[..., None], Callable[[str], None]]:
    """The hook's `record_spend` and `keep_turn_start` over this store and state."""
    spent = SpentTasks(state)

    def keep_turn_start(generation: str) -> None:
        if generation:
            kept.keep_entry(state, TURNS, generation, {"start": time.time()})

    def record_spend(step: Mapping[str, Any], operation: str | None, generation: str, task: str, at: float) -> None:
        stays.add_spend(engine, [step], operation=operation or None)
        started = kept.load(state, kept.key(TURNS, generation)) if generation else None
        kept.keep_entry(
            state,
            TURNS,
            generation or str(step.get("task") or task),
            {"task": task, "start": (started or {}).get("start"), "end": at},
        )
        spent.note({task})

    return record_spend, keep_turn_start
