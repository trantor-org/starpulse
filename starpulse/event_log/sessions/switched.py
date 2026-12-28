"""The sessions a task was switched away from, kept in the `state` bucket.

StarPulse may not reach the machine of one, so its process can run on. It is given no turn and delivers nothing, and it
is closed once its account's route answers. The mark stays after that: a person can reopen the conversation.

A mark is `replaced` once another session has started for its task, and `adopted` once the task is no longer its
session's to keep, which is when that session is closed.
"""

from collections.abc import Callable, Mapping
from typing import Any

from starpulse.event_log.state import kept
from starpulse.event_log.state.bucket import Bucket

_SWITCHED = "sessions.switched"


def mark(state: Bucket, session: str, task: str, harness: str, account: str, terminal: str) -> None:
    """Keep that `task` is moving away from `session`, which the adapter of `account` opened as `terminal`. It is closed
    only once `adopted`."""
    row: dict[str, Any] = {"task": task, "harness": harness, "account": account, "terminal": terminal}
    row |= {"replaced": False, "adopted": False, "closed": False}
    kept.keep_entry(state, _SWITCHED, session, row)


def unmark(state: Bucket, session: str) -> None:
    """Give `session` its task back: no other session was started for it."""
    kept.keep_entry(state, _SWITCHED, session, None)


def of(state: Bucket, session: str) -> dict[str, Any] | None:
    """The mark of `session`; None for one no task moved away from."""
    return kept.load(state, kept.key(_SWITCHED, session)) if session else None


def unclosed(state: Bucket) -> dict[str, dict[str, Any]]:
    """Each session whose task moved on that StarPulse has still to close, to its mark."""
    rows = kept.load_map(state, _SWITCHED).items()
    return {session: row for session, row in rows if row["adopted"] and not row["closed"]}


def replaced(state: Bucket, session: str) -> None:
    """Note that another session started for the task of `session`."""
    _note(state, session, "replaced")


def adopted(state: Bucket, session: str) -> None:
    """Note that the task of `session` is not its to keep, so it may now be closed."""
    _note(state, session, "adopted")


def gone(state: Bucket, local: Callable[[str], bool]) -> Callable[[str], bool]:
    """Whether a session is gone to the task actor: another one started for its task, whatever its machine can say,
    else what `local` answers."""
    return lambda session: bool((mark := of(state, session)) and mark["replaced"]) or local(session)


def recover(state: Bucket) -> None:
    """Settle the marks a stopped actor left, as no switch is asked again: a session nothing was started to replace
    gets its task back, and one that was replaced may be closed."""
    for session, row in kept.load_map(state, _SWITCHED).items():
        if not row["replaced"]:
            unmark(state, session)
        elif not row["adopted"]:
            adopted(state, session)


def closed(state: Bucket, session: str) -> None:
    _note(state, session, "closed")


def _note(state: Bucket, session: str, done: str) -> None:
    kept.swap_entry(state, _SWITCHED, session, lambda row: row and {**row, done: True})


def refusal(mark: Mapping[str, Any] | None) -> str:
    """What the session of `mark` is told when it asks for a turn or a delivery; empty with no mark."""
    if not mark:
        return ""
    return f"StarPulse moved {mark['task']} to a session on another account, so this one takes no more turns on it"
