"""The Board context: its public API is the native board and what a write returns; the layers behind it are `model` and `adapters`."""

import importlib
from typing import TYPE_CHECKING

from starpulse.board.model.commit_keys import CommitKeys
from starpulse.board.model.writes import COMMENT_CAP, Written

if TYPE_CHECKING:
    from starpulse.board.adapters.native import NativeBoard
    from starpulse.board.adapters.native_scan import NativeScan
    from starpulse.board.model.board_feed import BoardFeed, Followed, Resumable

#: The feed's names load on first use: it pulls in the read model, which a caller that only needs `Written` does not.
_FEED = frozenset({"BoardFeed", "Followed", "Resumable"})
#: The native board and scan pull yaml and the file adapters (~0.1 s), which a CLI read verb never needs.
_NATIVE = {"NativeBoard": "starpulse.board.adapters.native", "NativeScan": "starpulse.board.adapters.native_scan"}

__all__ = [
    "COMMENT_CAP",
    "BoardFeed",
    "CommitKeys",
    "Followed",
    "NativeBoard",
    "NativeScan",
    "Resumable",
    "Written",
]


def __getattr__(name: str) -> object:
    if name in _NATIVE:
        return getattr(importlib.import_module(_NATIVE[name]), name)
    if name not in _FEED:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    return getattr(importlib.import_module("starpulse.board.model.board_feed"), name)
