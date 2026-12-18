"""What a park on an incident owner writes: the dependency on the owner, the mark that tells it from any other, and the
owner's list of the tasks it parked."""

from collections.abc import Mapping, Sequence
from typing import Any


def changes(dependencies: Sequence[str], sources: Mapping[str, str]) -> dict[str, Any]:
    """The edit that parks a task, already waiting on `dependencies`, on each owner `sources` names with its incident's
    source, which marks the link it adds. Release reads `dependencies` alone, so a marked park is released as any other.
    The owner replaces any event the task waited on: a task holds one release gate."""
    return {"dependencies": [*dependencies, *sources], "incidentParks": dict(sources), "startCriteria": []}


def report(finder: str, tasks: Sequence[str], failure: str) -> str:
    """What an owner task is told of a finder: the failure it saw, its session and the tasks it holds."""
    return f"Failure: {failure}\nFound by session `{finder}` from {', '.join(tasks) or 'no task'}."


def with_parked(incident: Mapping[str, Any], names: Sequence[str]) -> dict[str, Any]:
    """The owner's incident record with each of `names` listed once among the tasks it parked."""
    return {**incident, "parked": list(dict.fromkeys([*incident.get("parked", ()), *names]))}
