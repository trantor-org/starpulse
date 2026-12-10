"""The adapters an install configures: one `adapter_config` row each, read and written through the Admin API.

A row holds whether the adapter runs and its settings as its kind validates them; a secret is held by the name of its
environment variable, never its value. A write commits the row, then tells the host (the core's `Running`) to open the
adapter's route and consumers or close them, so a restart finds the row and the running core agree.
"""

import time
from collections.abc import Mapping
from typing import Any, NamedTuple, Protocol

from sqlalchemy import select
from sqlalchemy.dialects import sqlite
from sqlalchemy.engine import Engine

from starpulse.event_log.tables import adapter_config
from starpulse.intake.catalog import Kind
from starpulse.intake.port import Adapter

__all__ = ["Adapters", "Host", "InvalidSettings", "Stored", "UnknownAdapter"]


class UnknownAdapter(LookupError):
    """The name is no kind of adapter this server knows."""


class InvalidSettings(ValueError):
    """The settings cannot run the adapter; the message names the key to fix."""


class Stored(NamedTuple):
    name: str
    enabled: bool
    settings: dict[str, Any]


class Host(Protocol):
    """What runs the adapters: the core's `Running`."""

    def enable(self, adapter: Adapter) -> None: ...

    def disable(self, name: str) -> None: ...


class Adapters:
    def __init__(self, engine: Engine, catalog: Mapping[str, Kind], host: Host | None = None) -> None:
        self._engine, self._catalog, self._host = engine, catalog, host

    def get(self, name: str) -> Stored:
        """The row of adapter `name`, or the off row with no settings for a known adapter never configured."""
        if name not in self._catalog:
            raise UnknownAdapter(name)
        with self._engine.connect() as db:
            row = db.execute(select(adapter_config).where(adapter_config.c.name == name)).first()
        return Stored(name, row.enabled, row.settings) if row else Stored(name, False, {})

    def listing(self) -> list[Stored]:
        """Every adapter this server knows, by name."""
        return [self.get(name) for name in sorted(self._catalog)]

    def put(self, name: str, on: bool, settings: Mapping[str, Any] | None) -> Stored:
        """Make `on` and `settings` (the stored ones when None) the row of adapter `name`, then run or stop it.

        Raises `UnknownAdapter`, or `InvalidSettings` with nothing stored. A host that cannot be reached raises
        `Unavailable` after the row is stored: the row is the truth, and the next start runs it."""
        kind = self._catalog.get(name)
        if kind is None:
            raise UnknownAdapter(name)
        kept = dict(self.get(name).settings if settings is None else settings)
        try:
            typed = kind.parse(kept)
        except ValueError as exc:
            raise InvalidSettings(str(exc)) from exc
        row = {"name": name, "enabled": on, "settings": kept, "updated_at": time.time()}
        upsert = sqlite.insert(adapter_config).values(row)
        with self._engine.begin() as db:
            db.execute(upsert.on_conflict_do_update(index_elements=[adapter_config.c.name], set_=row))
        if self._host and kind.build:
            if on:
                self._host.enable(kind.build(typed))
            else:
                self._host.disable(name)
        return Stored(name, on, kept)
