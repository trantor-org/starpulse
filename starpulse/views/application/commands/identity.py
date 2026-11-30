"""An item's identity as the API serves it: its UUID as `id`, its key beside it, and the aliases a rename left."""

from collections.abc import Mapping
from typing import Any


def served(record: Mapping[str, Any]) -> dict[str, Any]:
    """`record` with `id` the UUID (the key until one is stamped) and `key` the key the board files it under."""
    return {**{field: value for field, value in record.items() if field != "uuid"}, "id": record["uuid"] or record["id"], "key": record["id"]}


def named(record: Mapping[str, Any], noun: str, **more: Any) -> dict[str, Any]:
    """A write's reply: the item's key under `noun`, with its served `id` and `key` beside what the write adds."""
    item = served(record)
    return {noun: item["key"], "id": item["id"], "key": item["key"], **more}
