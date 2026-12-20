"""What autogenerate and the drift test compare a store at head against: every declared metadata, and the objects the
chain and the metadata disagree on left out."""

from starpulse.event_log.readmodel import read_model  # noqa: F401 - declares the read model's tables
from starpulse.event_log.store import metadata as store_metadata
from starpulse.event_log.tables import metadata

METADATA = [metadata, store_metadata]  # the read model's tables are in the first
#: Columns the release before this one still reads, so a later migration drops them (expand/contract).
_LEGACY_COLUMNS = {
    ("tasks", "meta"),
    *(("tasks", name) for name in ("created_at", "updated_at", "entered_at", "archived_at", "completed_at")),
    ("machine_tasks", "active_at"),
    ("adapter_config", "updated_at"),
    ("machine_active", "activated_at"),
    ("machine_events", "occurred_at"),
    ("machine_versions", "created_at"),
    ("policy_versions", "created_at"),
    ("pull_requests", "updated_at"),
    ("scheduler_settings", "enabled_at"),
    ("session_tasks", "dispatched_at"),
    ("run_history", "occurred_at"),
    ("runs", "started_at"),
    ("runs", "finished_at"),
}


def include_object(obj: object, name: str | None, *_: object) -> bool:
    table = getattr(obj, "table", None)
    return (getattr(table, "name", None), name) not in _LEGACY_COLUMNS
