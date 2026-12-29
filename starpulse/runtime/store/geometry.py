"""The Star Map geometry of the machines a config draws, saved by a migrate or a machine import."""

from pathlib import Path
from typing import Any

from sqlalchemy import Engine

from starpulse.board.adapters.native import board as native
from starpulse.runtime.collaborators import assembly
from starpulse.views.application.commands import geometry

__all__ = ["lay_out", "laid_out"]


def _drawn(config: Any, base: Path) -> tuple[Any, Any, str | None]:
    board, machines, *_ = assembly.declared(config, base)
    return machines, board.roles.wire(), native.declared_phases(config.board)[0]


def lay_out(config: Any, base: Path, engine: Engine) -> None:
    """Save the geometry of the machines `config` draws now, working out only what the store lacks."""
    geometry.save(engine, *_drawn(config, base))


def laid_out(config: Any, base: Path, engine: Engine) -> bool:
    return geometry.saved(engine, *_drawn(config, base))
