"""The SQL of a parsed filter over a list of completed tasks, whichever table answers each field."""

from collections.abc import Mapping, Sequence
from typing import Any

from starpulse.contracts.requests.filters import Term
from starpulse.event_log.schema.tables import stored

__all__ = ["clause"]


def clause(groups: Sequence[Sequence[Term]], params: dict[str, Any], columns: Mapping[str, str]) -> str:
    """`groups` as SQL over `columns`, the column each filtered field names, their values added to `params`."""
    where = []
    for group in groups:
        either = []
        for term in group:  # `op` is one `parse_filter` reads, and each is SQL's own for a time or a number
            name = f"at{len(params)}"
            params[name] = stored(term.value) if term.field == "completedOn" else term.value
            op = "IS NOT" if term.op == "!=" else term.op  # a task with no ratio is unlike every number
            either.append(f"{columns[term.field]} {op} :{name}")
        where.append(f"({' OR '.join(either)})")
    return " AND ".join(where) or "1"
