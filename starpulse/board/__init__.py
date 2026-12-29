"""The Board context: its public API is the native board, what a write returns, and what a command reads of a board without
one: its task keys and the project's machines. The layers behind it are `model` and `adapters`."""

import importlib
from typing import TYPE_CHECKING

from starpulse.board.model.commit_keys import CommitKeys
from starpulse.board.model.writes import COMMENT_CAP, Written

if TYPE_CHECKING:
    from starpulse.board.adapters.native.board import NativeBoard, task_keys
    from starpulse.board.adapters.native.scan import NativeScan
    from starpulse.board.adapters.project_machines import load as project_machines
    from starpulse.board.model.board_feed import BoardFeed

#: Each name that loads on first use, and where it is defined: the feed pulls in the read model, and the native board and
#: scan pull yaml and the file adapters (~0.1 s), which a caller that only needs `Written` or a CLI read verb never needs.
_LOADED = {
    "BoardFeed": ("starpulse.board.model.board_feed", "BoardFeed"),
    "NativeBoard": ("starpulse.board.adapters.native.board", "NativeBoard"),
    "NativeScan": ("starpulse.board.adapters.native.scan", "NativeScan"),
    "project_machines": ("starpulse.board.adapters.project_machines", "load"),
    "task_keys": ("starpulse.board.adapters.native.board", "task_keys"),
}

__all__ = [
    "COMMENT_CAP",
    "BoardFeed",
    "CommitKeys",
    "NativeBoard",
    "NativeScan",
    "Written",
    "project_machines",
    "task_keys",
]


def __getattr__(name: str) -> object:
    if name not in _LOADED:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module, attr = _LOADED[name]
    return getattr(importlib.import_module(module), attr)
