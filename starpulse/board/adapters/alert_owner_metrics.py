"""The open alert owner tasks as a Prometheus series, which the Page API serves on `/metrics`."""

from collections.abc import Collection, Mapping
from typing import Any


def escape_label(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def alert_owner_exposition(
    tasks: Collection[Mapping[str, Any]], prefix: str | None, done: str, now: float, final: str | None = None
) -> str:
    """The age at `now` of each open task, one series per label opening with `prefix`, whose rest names the alert; a
    closed task has none, and no prefix serves nothing."""
    if prefix is None:
        return ""
    name = "starpulse_alert_owner_task"
    lines = [f"# HELP {name} Seconds since an open alert owner task was created.", f"# TYPE {name} gauge"]
    for card in tasks:
        if card["state"] in (done, final):
            continue
        for label in card["labels"]:
            if not label.startswith(prefix):
                continue
            alert = escape_label(label.removeprefix(prefix))
            series = f'{name}{{alert="{alert}",task="{card["id"]}",lane="{card["state"]}"}}'
            lines.append(f"{series} {int(now - card['created'])}")
    return "\n".join([*lines, ""])
