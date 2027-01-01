"""The incident opens an agent asked for and the task actor has not yet made: a map of the `state` bucket (`kept`).

The API keeps a request per incident subject (`incident.<topic>.<key>`); the task actor records the incident on its owner
task, parks its finder on it and publishes it, then takes the request back. The two meet only here, so an
open asked while the actor was down is made when it returns.
"""

import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from starpulse.event_log.state import kept

if TYPE_CHECKING:  # annotation only
    from starpulse.event_log.state.bucket import Bucket
    from starpulse.event_log.wakes.wake import StopEvent

REQUESTED = "incidents.requested"
#: The lists of a request asked again that keep the items of both asks.
_UNION = ("cites", "finders")


def requested(state: Bucket) -> dict[str, dict[str, Any]]:
    """Each incident source whose open waits for the task actor: its `type`, `key`, `owner` task, `finder` session, the
    `finders` asked since the actor last took it, the `failures` each finder named, `failingPull`, the refs it `cites` and the `at` it was asked."""
    return {source: row for source, row in kept.load_map(state, REQUESTED).items() if isinstance(row, dict)}


def request(state: Bucket, source: str, row: dict[str, Any]) -> None:
    """Ask the task actor to open the incident `source` names. A request it has not yet taken keeps the first open's
    fields, adding the refs both cite and both finders, as a join's are once recorded."""
    failure = row.get("failure")
    asked: dict[str, Any] = {
        **{field: value for field, value in row.items() if field != "failure"},
        "finders": [row["finder"]],
        **({"failures": {row["finder"]: failure}} if failure else {}),
        "at": time.time(),
    }

    def joined(held: Any) -> dict[str, Any]:
        if not isinstance(held, dict):
            return asked
        both = {field: list(dict.fromkeys([*held.get(field, []), *asked.get(field, [])])) for field in _UNION}
        failures = {**held.get("failures", {}), **asked.get("failures", {})}
        return {**held, **both, **({"failures": failures} if failures else {}), "at": asked["at"]}

    kept.swap_entry(state, REQUESTED, source, joined)


def withdraw(state: Bucket, source: str, at: float) -> None:
    """Take the request back once the actor made it: a request asked again since, at another `at`, stays."""
    kept.swap_entry(
        state, REQUESTED, source, lambda row: None if isinstance(row, dict) and row.get("at") == at else row
    )


def follow_requested(requested: Callable[[], None], state: Bucket, stop: StopEvent) -> None:
    """Call `requested` at each request and once now, for one asked while the actor was down."""
    kept.follow(state, f"{REQUESTED}.>", requested, stop)
