"""What autogenerate and the drift test compare a store at head against: every declared metadata, and the objects the
chain and the metadata disagree on left out."""

from starpulse.event_log.readmodel import metadata as readmodel_metadata
from starpulse.event_log.store import metadata as store_metadata
from starpulse.event_log.tables import metadata
from starpulse.github.adapters.outbound import cursors, queue  # noqa: F401 - declare their tables on the inbox's metadata
from starpulse.github.adapters.outbound.inbox import metadata as github_metadata

METADATA = [metadata, store_metadata, readmodel_metadata, github_metadata]
#: A column the release before this one still reads, so a later migration drops it (expand/contract).
_LEGACY_COLUMN = ("starpulse_tasks", "meta")


def include_object(obj: object, name: str | None, *_: object) -> bool:
    table = getattr(obj, "table", None)
    return (getattr(table, "name", None), name) != _LEGACY_COLUMN
