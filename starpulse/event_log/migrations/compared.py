"""What autogenerate and the drift test compare a store at head against: every declared metadata, and the objects the
chain and the metadata disagree on left out."""

from starpulse.event_log.readmodel import read_model  # noqa: F401 - declares the read model's tables
from starpulse.event_log.store import metadata as store_metadata
from starpulse.event_log.tables import metadata

METADATA = [metadata, store_metadata]  # the read model's tables are in the first
#: A column the release before this one still reads, so a later migration drops it (expand/contract).
_LEGACY_COLUMN = ("tasks", "meta")


def include_object(obj: object, name: str | None, *_: object) -> bool:
    table = getattr(obj, "table", None)
    return (getattr(table, "name", None), name) != _LEGACY_COLUMN
