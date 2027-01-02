"""The adapters an install configures: one `adapter_config` row each, read and written through the Admin API.

A row holds whether the adapter runs and its settings as its kind validates them; a secret is held by the name of its
environment variable, never its value. A write commits the row and starts or stops nothing: the next reload applies it.
"""

import time
from collections.abc import Mapping
from typing import Any, NamedTuple

from sqlalchemy import select
from sqlalchemy.engine import Engine

from starpulse.event_log.schema.tables import adapter_config
from starpulse.event_log.writer import client
from starpulse.event_log.writer.writes import PutAdapterConfig
from starpulse.intake.declaration.catalog import Kind

__all__ = ["Adapters", "InvalidSettings", "Stored", "UnknownAdapter"]


class UnknownAdapter(LookupError):
    """The name is no kind of adapter this server knows."""


class InvalidSettings(ValueError):
    """The settings cannot run the adapter; the message names the key to fix."""


class Stored(NamedTuple):
    name: str
    enabled: bool
    settings: dict[str, Any]
    id: str | None = None
    """Its row's; None while it has none, before a server has started on the store."""


class Adapters:
    def __init__(self, engine: Engine, catalog: Mapping[str, Kind]) -> None:
        self._engine, self._catalog = engine, catalog

    def get(self, name: str) -> Stored:
        """The row of adapter `name`, or the off row with no settings for a known adapter never configured."""
        if name not in self._catalog:
            raise UnknownAdapter(name)
        with self._engine.connect() as db:
            row = db.execute(select(adapter_config).where(adapter_config.c.name == name)).first()
        return Stored(name, row.enabled, row.settings, row.id) if row else Stored(name, False, {})

    def listing(self) -> list[Stored]:
        """Every adapter this server knows, by name."""
        return [self.get(name) for name in sorted(self._catalog)]

    def put(self, name: str, on: bool | None, settings: Mapping[str, Any] | None) -> Stored:
        """Make `on` and `settings` (each the stored one when None) the row of adapter `name`.

        Raises `UnknownAdapter`, or `InvalidSettings` with nothing stored. The next reload runs or stops the adapter."""
        kind = self._catalog.get(name)
        if kind is None:
            raise UnknownAdapter(name)
        stored = self.get(name)
        kept = stored.settings if settings is None else settings
        change = PutAdapterConfig(
            adapter=name,
            enabled=on,
            settings=None if settings is None else dict(settings),
            unreadable=kind.readable(kept),
            updated_on=time.time(),
        )

        def judged() -> PutAdapterConfig:
            try:
                kind.parse(kept)
            except ValueError as exc:
                raise InvalidSettings(str(exc)) from exc
            return change.model_copy(update={"enabled": stored.enabled if on is None else on, "settings": dict(kept)})

        try:
            client.write(self._engine, change, judged)
        except client.WriteInvalid as refused:
            raise InvalidSettings(str(refused)) from refused
        return self.get(name)
