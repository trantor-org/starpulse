"""What autogenerate and the drift test compare a store at head against: every declared metadata, and the objects the
chain and the metadata disagree on left out."""

from starpulse.event_log.readmodel import read_model  # noqa: F401 - declares the read model's tables
from starpulse.event_log.schema.tables import metadata
from starpulse.event_log.store import metadata as store_metadata

METADATA = [metadata, store_metadata]  # the read model's tables are in the first
#: Columns, and indexes, the release before this one still reads, so a later migration drops them (expand/contract).
_LEGACY_COLUMNS = {("tasks", name) for name in ("meta", "adr_needed", "duplicate_search", "duplicate_resolution")}
#: Tables a migration fills only for its downgrade, so a later migration drops them.
_KEPT_TABLES = {"merge_criteria_removed", "merge_wait_criteria_removed"}


def include_object(obj: object, name: str | None, *_: object) -> bool:
    table = getattr(obj, "table", None)
    return name not in _KEPT_TABLES and (getattr(table, "name", None), name) not in _LEGACY_COLUMNS
