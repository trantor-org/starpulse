"""What is kept of accounts' usage limits: the usage their status lines post, and the task sessions that stopped on a
limit and that the task actor has not yet answered.

A meter's usage is the windows last posted for it, an entry of the `reported` map in the `state` bucket. A session's `StopFailure` hook reports the stop to the Claude Code receiver, which keeps it here as the task's entry of the
`stopped` map in the `state` bucket (`kept`). The task actor follows the state, answers each stop once (a move to an account with room, or a wait
for room) and takes the entry back, so the hook never decides a resume itself. An entry stays while nothing has
replaced its session, since it alone says that session takes no turn: a parked task's until the task is worked again,
with the words a `wake` owes the session that will replace it, and one marked `failed`, whose replacement could not
start.
"""

import time
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

from starpulse.event_log.state import kept
from starpulse.event_log.tasks.incident_scope import token

if TYPE_CHECKING:  # annotation only
    from starpulse.event_log.state.bucket import Bucket
    from starpulse.event_log.wakes.wake import StopEvent

STOPPED = "usage-limits.stopped"
#: The accounts a stop left full, outliving the stop's own entry, which the actor takes back once it answers.
_HELD = "usage-limits.held"
_REPORTED = "usage-limits.reported"
#: Each task a paused board kept waiting, to the session it waits to carry on, until a resume of it goes through.
_PAUSED = "usage-limits.paused"


def keep_usage(state: Bucket, meter: str, windows: Mapping[str, Mapping[str, float]]) -> None:
    """Keep `windows` as the usage of `meter`, in place of what it was."""
    kept.keep_entry(state, _REPORTED, meter, windows)


def usage(state: Bucket) -> dict[str, dict[str, dict[str, float]]]:
    """Each meter's last posted windows, as each window's `used_percentage` and `resets_at` epoch."""
    return kept.load_map(state, _REPORTED)


def report(state: Bucket, task: str, session: str, until: float, at: float | None = None) -> None:
    """Keep `task`'s session `session` as stopped on a usage limit its account lifts at `until`, heard at `at` (now).
    A `wake` still owed to that session's replacement stays."""
    row = {"session": session, "until": until, "at": time.time() if at is None else at}

    def heard(held: Any) -> dict[str, Any]:
        owed = isinstance(held, dict) and held.get("session") == session and "wake" in held
        return row | {"wake": held["wake"]} if owed else row

    kept.swap_entry(state, STOPPED, task, heard)


def amend(state: Bucket, task: str, at: float, **fields: Any) -> None:
    """Set each of `fields` on `task`'s stop heard at `at`, dropping one given None; a stop heard since stays as it is."""

    def amended(row: Any) -> Any:
        if not isinstance(row, dict) or row.get("at") != at:
            return row
        return {name: value for name, value in (row | fields).items() if value is not None}

    kept.swap_entry(state, STOPPED, task, amended)


def stopped(state: Bucket) -> dict[str, dict[str, Any]]:
    """Each task whose usage-limit stop is not yet answered: its `session`, the `until` epoch its account is full to,
    the `at` it was heard, and any `wake`, `failed` or `parked` kept on it since."""
    return {task: row for task, row in kept.load_map(state, STOPPED).items() if isinstance(row, dict)}


def stopped_among(state: Bucket, sessions: set[str]) -> set[str]:
    """Those of `sessions`, each a session id or the token its consumer is named by, stopped on a usage limit and not
    yet answered: one takes no line meanwhile, as a turn on it would spend paid credits."""
    held = {row["session"] for row in stopped(state).values()}
    return sessions & (held | {token(session) for session in held})


def stop_of(state: Bucket, task: str) -> dict[str, Any] | None:
    """`task`'s unanswered usage-limit stop, as `stopped` gives it, None for none."""
    row = kept.load(state, kept.key(STOPPED, task))
    return row if isinstance(row, dict) else None


def settle(state: Bucket, task: str, heard_by: float) -> None:
    """Take back `task`'s answered stop, heard no later than `heard_by`: a stop heard again since stays."""
    kept.swap_entry(
        state, STOPPED, task, lambda row: None if isinstance(row, dict) and row.get("at", 0) <= heard_by else row
    )


def hold(state: Bucket, harness: str, account: str, until: float) -> None:
    """Keep `harness`'s account `account` as full until the epoch `until`, or a later one it is already held to."""
    kept.swap_entry(state, _HELD, f"{harness}/{account}", lambda held_to: max(until, held_to or 0))


def held_until(state: Bucket, harness: str) -> dict[str, float]:
    """Each account of `harness` a usage-limit stop still holds as full, to the epoch it is held to."""
    now, prefix = time.time(), f"{harness}/"
    return {
        entry.removeprefix(prefix): until
        for entry, until in kept.load_map(state, _HELD).items()
        if entry.startswith(prefix) and until > now
    }


def held(state: Bucket, harness: str) -> set[str]:
    """The names of `harness`'s accounts a usage-limit stop still holds as full."""
    return set(held_until(state, harness))


def keep_paused(state: Bucket, task: str, session: str) -> None:
    """Keep that `task` waits, on a paused board, to carry `session` on."""
    kept.keep_entry(state, _PAUSED, task, session)


def paused_session(state: Bucket, task: str) -> str | None:
    """The session `task` waited to carry on, None when it has not waited since its last resume."""
    return kept.load(state, kept.key(_PAUSED, task))


def forget_paused(state: Bucket, task: str) -> None:
    """Drop `task`'s wait: a resume of it went through."""
    kept.keep_entry(state, _PAUSED, task, None)


def follow_usage(posted: Callable[[], None], state: Bucket, stop: StopEvent) -> None:
    """Call `posted` at each change of the posted usage and once now."""
    kept.follow(state, f"{_REPORTED}.>", posted, stop)


def follow(heard: Callable[[], None], state: Bucket, stop: StopEvent) -> None:
    """Call `heard` at each change of the stops and once now, for a stop heard while the actor was down."""
    kept.follow(state, f"{STOPPED}.>", heard, stop)
