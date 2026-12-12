"""Settings become `scheduler_settings`, `ui_preferences` and `harness_config`, and the `settings` table is dropped.

Each operator setting the key/value table held is copied into a typed column: the scheduler's switch, full-accounts flag,
harness, per-harness session caps, quiet hours and cpu and memory limits into the one row of `scheduler_settings`; the
Admin display, theme and Board keeps into the one row of `ui_preferences`; the harness config into one `harness_config`
row per harness. A value the models refuse reads as its default, as the readers did. The outbox cursor the table kept
moves to the `event_outbox.head` checkpoint, and a `migrations.*` row an earlier revision kept for its downgrade to a
`settings:` checkpoint. The one-time flags, the worker cursors and `forward.runtime` the table
held are not copied: nothing reads them. The derived-stamp checkpoints stay, unread: the release before this one still reads them, so a later one deletes them.

A store from before revision 0113 gets the criteria that revision deleted back from History, once: a store that
recorded its restore already holds them. Downgrade recreates `settings` from the tables, with the rows the code before
this read, and drops the tables.

Revision ID: a7c3e9f5b2d1
Revises: c5d1e8a47b36
"""

import json
import time
import uuid
from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from alembic import op
from pydantic import BaseModel, ValidationError

from starpulse.contracts.api.dto.admin import Board, Prefs, Theme
from starpulse.contracts.settings import HarnessConfig, SchedulerSettings, UiPreferences
from starpulse.event_log.readmodel.lost_criteria import restore

revision: str = "a7c3e9f5b2d1"
down_revision: str | tuple[str, ...] | None = "c5d1e8a47b36"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

renames_or_drops = True

_HEAD = "event_outbox.head"
_RESTORED = "derived-stamp:lost-criteria"
_MIGRATIONS = "settings:"  # the checkpoint prefix of a `migrations.*` settings row
_CAPS = {"claude-code": "session_cap_claude_code", "cursor": "session_cap_cursor"}
_HARNESS_KEYS = ("label", "sessions", "reason", "tiers")
_GROUPS = (
    ("harness",),
    ("session_cap_claude_code",),
    ("session_cap_cursor",),
    ("cpu_limit",),
    ("memory_limit",),
    ("quiet_start", "quiet_end", "quiet_timezone"),
)


def _kept(bind: sa.Connection) -> dict[str, tuple[Any, float]]:
    rows = bind.execute(sa.text("SELECT key, value, updated_at FROM settings")).all()
    # SQLite hands a JSON number back as a number, not its text
    return {key: (json.loads(value) if isinstance(value, str) else value, at) for key, value, at in rows}


def _value(kept: dict[str, tuple[Any, float]], key: str) -> Any:
    return kept[key][0] if key in kept else None


def _scheduler(kept: dict[str, tuple[Any, float]]) -> dict[str, Any]:
    """The `scheduler_settings` row the kept settings make; a value the model refuses is the default."""
    row: dict[str, Any] = {"id": 1}
    row["enabled"] = _value(kept, "scheduler.enabled") is True
    row["enabled_at"] = kept["scheduler.enabled"][1] if "scheduler.enabled" in kept else None
    row["full_accounts"] = _value(kept, "scheduler.full_accounts") is True
    harness = _value(kept, "scheduler.harness")
    if harness in _CAPS:
        row["harness"] = harness
    caps = _value(kept, "scheduler.session_caps")
    for name, value in (caps if isinstance(caps, dict) else {}).items():
        if name in _CAPS:
            row[_CAPS[name]] = value
    limits = _value(kept, "scheduler.capacity_limits")
    for name, value in (limits if isinstance(limits, dict) else {}).items():
        if name in ("cpu", "memory"):
            row[f"{name}_limit"] = value
    quiet = _value(kept, "scheduler.quiet_hours")
    if isinstance(quiet, dict):
        row |= {f"quiet_{name}": quiet.get(name) for name in ("start", "end", "timezone")}
    for group in _GROUPS:  # a group the model refuses reads as its default
        try:
            SchedulerSettings.model_validate({key: row[key] for key in group if key in row})
        except ValidationError:
            for key in group:
                row.pop(key, None)
    return row


def _section[M: BaseModel](model: type[M], display: dict[str, Any], key: str) -> M:
    try:
        return model.model_validate(display.get(key, {}))
    except ValidationError:
        return model()


def _ui(kept: dict[str, tuple[Any, float]]) -> dict[str, Any]:
    """The `ui_preferences` row the kept display makes; a section the models refuse is its defaults, as the Admin read."""
    display = _value(kept, "admin.display")
    display = display if isinstance(display, dict) else {}

    prefs, theme, board = (
        _section(Prefs, display, "prefs"),
        _section(Theme, display, "theme"),
        _section(Board, display, "board"),
    )
    row: dict[str, Any] = {
        "scale": prefs.scale,
        "motion": prefs.motion,
        "opens_on": prefs.opensOn,
        "density": prefs.density,
        "clock": prefs.clock,
        "theme_pack": theme.pack,
        "theme_background": theme.background,
        "theme_imported": [each.model_dump() for each in theme.imported],
        "starmap_keep": board.starmap.keep,
        "starmap_hours": board.starmap.hours,
        "kanban_keep": board.kanban.keep,
        "kanban_hours": board.kanban.hours,
    }
    try:
        UiPreferences.model_validate(row)
    except ValidationError:  # a chosen pack or background no imported entry holds
        row |= {"theme_pack": "starpulse", "theme_background": "slate", "theme_imported": []}
    return {"id": 1, **row}


def _harness_rows(kept: dict[str, tuple[Any, float]]) -> list[dict[str, Any]]:
    """One row per harness of the kept config, or none when any of it is refused: the declared config holds then."""
    config = _value(kept, "harnesses")
    harnesses = config.get("harnesses") if isinstance(config, dict) else None
    rows = []
    try:
        for name, spec in (harnesses if isinstance(harnesses, dict) else {}).items():
            row = HarnessConfig.model_validate(
                {"harness": name, **{key: spec[key] for key in _HARNESS_KEYS if key in spec}}
            )
            rows.append(row.model_dump(mode="json", exclude_none=False))
    except ValidationError, TypeError:
        return []
    return rows


def upgrade() -> None:
    bind = op.get_bind()
    kept = _kept(bind)
    op.create_table(
        "scheduler_settings",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.text("0")),
        sa.Column("enabled_at", sa.Float()),
        sa.Column("full_accounts", sa.Boolean(), nullable=False, server_default=sa.text("0")),
        sa.Column("harness", sa.String(), nullable=False, server_default=sa.text("'claude-code'")),
        sa.Column("session_cap_claude_code", sa.Integer()),
        sa.Column("session_cap_cursor", sa.Integer()),
        sa.Column("quiet_start", sa.String()),
        sa.Column("quiet_end", sa.String()),
        sa.Column("quiet_timezone", sa.String()),
        sa.Column("cpu_limit", sa.Float()),
        sa.Column("memory_limit", sa.Float()),
        sa.CheckConstraint("id = 1", name="ck_scheduler_settings_one_row"),
        sa.CheckConstraint("harness IN ('claude-code', 'cursor')", name="ck_scheduler_settings_harness"),
        sa.CheckConstraint("session_cap_claude_code > 0 AND session_cap_cursor > 0", name="ck_scheduler_settings_caps"),
        sa.CheckConstraint(
            "cpu_limit > 0 AND cpu_limit <= 100 AND memory_limit > 0 AND memory_limit <= 100",
            name="ck_scheduler_settings_limits",
        ),
    )
    op.create_table(
        "ui_preferences",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("scale", sa.Integer(), nullable=False, server_default=sa.text("100")),
        sa.Column("motion", sa.Boolean(), nullable=False, server_default=sa.text("1")),
        sa.Column("opens_on", sa.String(), nullable=False, server_default=sa.text("'constellation'")),
        sa.Column("density", sa.String(), nullable=False, server_default=sa.text("'comfortable'")),
        sa.Column("clock", sa.String(), nullable=False, server_default=sa.text("'24'")),
        sa.Column("theme_pack", sa.String(), nullable=False, server_default=sa.text("'starpulse'")),
        sa.Column("theme_background", sa.String(), nullable=False, server_default=sa.text("'slate'")),
        sa.Column("theme_imported", sa.JSON(), nullable=False, server_default=sa.text("'[]'")),
        sa.Column("starmap_keep", sa.String(), nullable=False, server_default=sa.text("'hours'")),
        sa.Column("starmap_hours", sa.Float(), nullable=False, server_default=sa.text("24")),
        sa.Column("kanban_keep", sa.String(), nullable=False, server_default=sa.text("'hours'")),
        sa.Column("kanban_hours", sa.Float(), nullable=False, server_default=sa.text("24")),
        sa.CheckConstraint("id = 1", name="ck_ui_preferences_one_row"),
        sa.CheckConstraint("scale >= 85 AND scale <= 150 AND scale % 5 = 0", name="ck_ui_preferences_scale"),
        sa.CheckConstraint("opens_on IN ('constellation', 'kanban')", name="ck_ui_preferences_opens_on"),
        sa.CheckConstraint("density IN ('comfortable', 'compact')", name="ck_ui_preferences_density"),
        sa.CheckConstraint("clock IN ('24', '12')", name="ck_ui_preferences_clock"),
        sa.CheckConstraint("starmap_keep IN ('midnight', 'hours', 'off')", name="ck_ui_preferences_starmap_keep"),
        sa.CheckConstraint("kanban_keep IN ('midnight', 'hours', 'off')", name="ck_ui_preferences_kanban_keep"),
        sa.CheckConstraint(
            "starmap_hours >= 1 AND starmap_hours <= 720 AND kanban_hours >= 1 AND kanban_hours <= 720",
            name="ck_ui_preferences_hours",
        ),
    )
    op.create_table(
        "harness_config",
        sa.Column("harness", sa.String(), primary_key=True),
        sa.Column("label", sa.String(), nullable=False),
        sa.Column("sessions", sa.Boolean(), nullable=False),
        sa.Column("reason", sa.String()),
        sa.Column("tiers", sa.JSON(), nullable=False),
        sa.CheckConstraint("harness IN ('claude-code', 'cursor')", name="ck_harness_config_harness"),
    )

    scheduler, ui = _scheduler(kept), _ui(kept)
    bind.execute(
        sa.text(
            f"INSERT INTO scheduler_settings ({', '.join(scheduler)}) VALUES ({', '.join(':' + k for k in scheduler)})"
        ),
        scheduler,
    )
    bind.execute(
        sa.text(f"INSERT INTO ui_preferences ({', '.join(ui)}) VALUES ({', '.join(':' + k for k in ui)})"),
        {**ui, "theme_imported": json.dumps(ui["theme_imported"])},
    )
    for row in _harness_rows(kept):
        bind.execute(
            sa.text(
                "INSERT INTO harness_config (harness, label, sessions, reason, tiers) VALUES (:harness, :label, :sessions, :reason, :tiers)"
            ),
            {**row, "tiers": json.dumps(row["tiers"])},
        )
    bind.execute(  # what an earlier revision kept for its own downgrade to read
        sa.text(
            f"INSERT OR REPLACE INTO checkpoints (name, position, state, saved_at) "
            f"SELECT '{_MIGRATIONS}' || key, 0, value, updated_at FROM settings WHERE key LIKE 'migrations.%'"
        )
    )
    if _HEAD in kept:
        bind.execute(
            sa.text(
                "INSERT OR REPLACE INTO checkpoints (name, position, state, saved_at) VALUES (:name, :position, NULL, :at)"
            ),
            {"name": _HEAD, "position": int(kept[_HEAD][0]), "at": kept[_HEAD][1]},
        )

    if bind.execute(sa.text("SELECT 1 FROM checkpoints WHERE name = :name"), {"name": _RESTORED}).first() is None:
        restore(bind)
    op.drop_table("settings")


def _document(bind: sa.Connection) -> dict[str, tuple[Any, float]]:
    """The settings a store at the revision before this one holds for what the tables hold, each with the time it was written."""
    now = time.time()
    found: dict[str, tuple[Any, float]] = {}
    scheduler = bind.execute(sa.text("SELECT * FROM scheduler_settings")).mappings().first()
    if scheduler is not None:
        if scheduler["enabled_at"] is not None:
            found["scheduler.enabled"] = (bool(scheduler["enabled"]), scheduler["enabled_at"])
        if scheduler["full_accounts"]:
            found["scheduler.full_accounts"] = (True, now)
        found["scheduler.harness"] = (scheduler["harness"], now)
        if caps := {name: scheduler[column] for name, column in _CAPS.items() if scheduler[column] is not None}:
            found["scheduler.session_caps"] = (caps, now)
        if limits := {
            name: scheduler[f"{name}_limit"] for name in ("cpu", "memory") if scheduler[f"{name}_limit"] is not None
        }:
            found["scheduler.capacity_limits"] = (limits, now)
        if scheduler["quiet_start"] is not None:
            found["scheduler.quiet_hours"] = (
                {
                    "start": scheduler["quiet_start"],
                    "end": scheduler["quiet_end"],
                    "timezone": scheduler["quiet_timezone"],
                },
                now,
            )
    ui = bind.execute(sa.text("SELECT * FROM ui_preferences")).mappings().first()
    if ui is not None:
        found["admin.display"] = (
            {
                "prefs": {
                    "scale": ui["scale"],
                    "motion": bool(ui["motion"]),
                    "opensOn": ui["opens_on"],
                    "density": ui["density"],
                    "clock": ui["clock"],
                },
                "theme": {
                    "pack": ui["theme_pack"],
                    "background": ui["theme_background"],
                    "imported": json.loads(ui["theme_imported"]),
                },
                "board": {
                    "starmap": {"keep": ui["starmap_keep"], "hours": ui["starmap_hours"]},
                    "kanban": {"keep": ui["kanban_keep"], "hours": ui["kanban_hours"]},
                },
            },
            now,
        )
    harnesses = (
        bind.execute(sa.text("SELECT harness, label, sessions, reason, tiers FROM harness_config")).mappings().all()
    )
    if harnesses:
        tiers = {name: json.loads(row["tiers"]) for row in harnesses for name in [row["harness"]]}
        found["harnesses"] = (
            {
                "tiers": list(next(iter(tiers.values()))),
                "harnesses": {
                    row["harness"]: {
                        "label": row["label"],
                        "sessions": bool(row["sessions"]),
                        "reason": row["reason"],
                        "tiers": tiers[row["harness"]],
                    }
                    for row in harnesses
                },
            },
            now,
        )
    for name, state, at in bind.execute(
        sa.text("SELECT name, state, saved_at FROM checkpoints WHERE name LIKE :prefix"),
        {"prefix": f"{_MIGRATIONS}migrations.%"},
    ):
        found[name.removeprefix(_MIGRATIONS)] = (json.loads(state) if isinstance(state, str) else state, at)
    head = bind.execute(
        sa.text("SELECT position, saved_at FROM checkpoints WHERE name = :name"), {"name": _HEAD}
    ).first()
    if head is not None:
        found[_HEAD] = (head[0], head[1])
    return found


def downgrade() -> None:
    bind = op.get_bind()
    held = _document(bind)
    op.create_table(
        "settings",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("key", sa.String(), nullable=False, unique=True),
        sa.Column("value", sa.JSON(), nullable=False),
        sa.Column("updated_at", sa.Float(), nullable=False),
    )
    for key, (value, at) in held.items():
        bind.execute(
            sa.text("INSERT INTO settings (id, key, value, updated_at) VALUES (:id, :key, :value, :at)"),
            {"id": str(uuid.uuid7()), "key": key, "value": json.dumps(value), "at": at},
        )
    bind.execute(
        sa.text("DELETE FROM checkpoints WHERE name = :name OR name LIKE :kept"),
        {"name": _HEAD, "kept": f"{_MIGRATIONS}migrations.%"},
    )
    op.drop_table("harness_config")
    op.drop_table("ui_preferences")
    op.drop_table("scheduler_settings")
