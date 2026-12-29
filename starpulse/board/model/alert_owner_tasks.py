"""The open tasks answering each alert, which `GET /api/v1/alertOwnerTasks` lists."""

from collections.abc import Callable, Collection, Iterable, Mapping
from typing import Any


def alert_owner_tasks(
    tasks: Collection[Mapping[str, Any]],
    prefix: str | None,
    done: str | None,
    final: str | None,
    referrers: Callable[[str, Collection[str]], Iterable[tuple[list[str], list[str]]]],
) -> list[tuple[str, Mapping[str, Any]]]:
    """Each alert and an open task answering it: one pair per label opening with `prefix`, whose rest names the alert. An
    open task carrying the label answers it; when none does, the open tasks referenced by the newest closed task with the
    label that `referrers` answers do. No prefix answers nothing."""
    if prefix is None:
        return []
    cards = {card["id"]: card for card in tasks if card["state"] not in (done, final)}
    fixes: dict[str, list[str]] = {}
    for labels, references in referrers(prefix, list(cards)):
        fixes |= dict.fromkeys(labels, [ref.upper() for ref in references if ref.upper() in cards])
    owners: dict[str, list[str]] = {}
    for task_id, card in cards.items():
        for label in card["labels"]:
            owners.setdefault(label, []).append(task_id)
    return [
        (label.removeprefix(prefix), cards[task_id])
        for label, ids in (fixes | owners).items()
        if label.startswith(prefix)
        for task_id in ids
    ]
