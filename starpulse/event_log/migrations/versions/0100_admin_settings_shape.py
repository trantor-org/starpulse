"""Rewrite Admin's kept choices from the `display` and `theme` shape to the mock's `prefs` and `theme` one.

`display` becomes `prefs`, its `view` named `opensOn`; the theme's `bg` becomes `background` and its `packs` and `bgs`
one `imported` list. A downgrade writes the earlier shape back, so the release before this one reads the same choices.

Revision ID: 0100
Revises: 0099
"""

from collections.abc import Callable, Sequence
from typing import Any

import sqlalchemy as sa
from alembic import op

revision: str = "0100"
down_revision: str | tuple[str, ...] | None = "0099"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_KEY = "admin.display"


def _renamed(value: dict[str, Any], old: str, new: str) -> dict[str, Any]:
    return {new if key == old else key: item for key, item in value.items()}


def _others(kept: dict[str, Any], group: str) -> dict[str, Any]:
    return {key: item for key, item in kept.items() if key not in (group, "theme")}


def _upgraded(kept: dict[str, Any]) -> dict[str, Any]:
    theme = kept.get("theme", {})
    shape = {"pack": theme.get("pack"), "background": theme.get("bg")}
    imported = [*theme.get("packs", []), *theme.get("bgs", [])]
    return _others(kept, "display") | {
        "prefs": _renamed(kept.get("display", {}), "view", "opensOn"),
        "theme": {key: item for key, item in shape.items() if item is not None} | {"imported": imported},
    }


def _downgraded(kept: dict[str, Any]) -> dict[str, Any]:
    theme = kept.get("theme", {})
    imported = theme.get("imported", [])
    shape = {"pack": theme.get("pack"), "bg": theme.get("background")}
    return _others(kept, "prefs") | {
        "display": _renamed(kept.get("prefs", {}), "opensOn", "view"),
        "theme": {key: item for key, item in shape.items() if item is not None}
        | {"packs": [x for x in imported if "pack" in x], "bgs": [x for x in imported if "n" in x]},
    }


def _rewrite(shape: Callable[[dict[str, Any]], dict[str, Any]], group: str, field: str) -> None:
    settings = sa.table("starpulse_settings", sa.column("key"), sa.column("value", sa.JSON))
    db = op.get_bind()
    kept = db.execute(sa.select(settings.c.value).where(settings.c.key == _KEY)).scalar()
    if isinstance(kept, dict) and kept and group not in kept and field not in kept.get("theme", {}):
        db.execute(sa.update(settings).where(settings.c.key == _KEY).values(value=shape(kept)))


def upgrade() -> None:
    _rewrite(_upgraded, "prefs", "imported")


def downgrade() -> None:
    _rewrite(_downgraded, "display", "packs")
