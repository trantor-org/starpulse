"""The upsert the Task row writers share."""

from sqlalchemy import Table, or_
from sqlalchemy.dialects import sqlite
from sqlalchemy.sql import Insert


def upsert_changed(table: Table, keys: tuple[str, ...], fields: tuple[str, ...]) -> Insert:
    """An insert that, on a row holding its keys, updates only when one of `fields` differs."""
    new = sqlite.insert(table)
    return new.on_conflict_do_update(
        index_elements=keys,
        set_={field: new.excluded[field] for field in fields},
        where=or_(*(table.c[field].is_not(new.excluded[field]) for field in fields)),
    )
