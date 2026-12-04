"""The policy that governs the lanes: the database's rows when it holds any, else the board machine and `[board]`."""

from pathlib import Path
from typing import Any

from sqlalchemy import Engine

from starpulse.board.adapters import policy_store
from starpulse.board.model.policy import Policy, from_files
from starpulse.board.model.policy_diff import Rows, rows
from starpulse.machine_engine.adapters.machine_loader import read_shared


def load_policy(engine: Engine, board: dict[str, Any], base: Path) -> tuple[str, Policy]:
    """The policy and where it came from, `database` or `files`."""
    machine = board.get("machine")
    return policy_store.load(engine, lambda: from_files(read_shared(base / str(machine)) if machine else {}, board))


def policy_rows(engine: Engine, board: dict[str, Any], base: Path) -> Rows:
    """What `/api/machines/board` serves under `policies`: the governing policy's table rows."""
    with engine.connect() as db:
        held = policy_store.stored_rows(db)
    return held if any(held.values()) else rows(load_policy(engine, board, base)[1])
