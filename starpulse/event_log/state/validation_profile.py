"""The validation profile as last applied, in one row of the store. Only what applies a profile writes it, while no
writer holds the store: the writer child, before it becomes the writer."""

from dataclasses import dataclass, field, replace
from typing import Any

from sqlalchemy import Connection, Engine, select
from sqlalchemy.dialects import sqlite

from starpulse.event_log.database.pinned import writing
from starpulse.event_log.schema.tables import validation_profile

_COLUMNS = ("revision", "rules", "refused_file", "refused_reason")


@dataclass(frozen=True)
class KeptProfile:
    """The applied rules, which `revision` counts the changes of, and the file refused since, if any."""

    revision: int = 0
    rules: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    refused_file: str | None = None
    refused_reason: str | None = None


def _read(db: Connection) -> KeptProfile:
    row = db.execute(select(*(validation_profile.c[name] for name in _COLUMNS))).mappings().first()
    return KeptProfile(**row) if row else KeptProfile()


def kept_profile(engine: Engine) -> KeptProfile:
    with engine.connect() as db:
        return _read(db)


def _write(db: Connection, kept: KeptProfile) -> None:
    values = {name: getattr(kept, name) for name in _COLUMNS}
    upsert = sqlite.insert(validation_profile).values(slot=1, **values)
    db.execute(upsert.on_conflict_do_update(index_elements=[validation_profile.c.slot], set_=values))


def keep_rules(engine: Engine, rules: dict[str, list[dict[str, Any]]]) -> KeptProfile:
    """Keep `rules` as the applied ones, raising the revision when they differ, and forget any refused file. Takes no
    write lock when nothing changes, so a writer starts against a busy store."""
    held = kept_profile(engine)
    kept = KeptProfile(held.revision + (rules != held.rules), rules)
    if kept != held:
        with writing(engine) as db:
            _write(db, kept)
    return kept


def keep_refusal(engine: Engine, file: str, reason: str) -> KeptProfile:
    """Note that `file` was refused for `reason`, leaving the applied rules and their revision. Takes no write lock
    when that refusal is already noted."""
    held = kept_profile(engine)
    kept = replace(held, refused_file=file, refused_reason=reason)
    if kept != held:
        with writing(engine) as db:
            _write(db, kept)
    return kept
