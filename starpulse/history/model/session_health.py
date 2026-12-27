"""Which task each signal of a session belongs to, as a transcript reads it.

A session's spend does not use this: the ledger bills a session to the task the board's task actor bound it to
(`history.model.ledger`). A transcript read has no binding, so the task a signal belongs to is the one the
session's launch branch names under the board's `TaskKeys`, until a `claim` signal (a command or a `Skill` call the
`[analytics]` `claims` patterns matched) or a `branch` signal (a shell's `git switch` or `git checkout`) names another.
A launch branch that names no task leaves the session's first signals with none to hold, so they belong to the first
task a claim or branch signal names: a session's work before its claim is that task's work. A switch to a ref that names
no task leaves the task as it was, so `git checkout -- file` or a trip back to `main` does not drop a session's work from
its slice.
"""

from collections.abc import Iterator

from starpulse.contracts.events.adapter_records import TaskKeys
from starpulse.contracts.sessions.signals import Signal

__all__ = ["attributed"]


def attributed(ordered: list[Signal], keys: TaskKeys | None) -> Iterator[tuple[str | None, Signal]]:
    """Each signal of one session, oldest first, with the task it belongs to (see the module docstring)."""
    task = keys.for_branch(ordered[0].branch) if keys and ordered else None
    tasks: list[str | None] = []
    for s in ordered:
        if s.kind == "claim" and keys and keys.matches(s.name):
            task = s.name
        elif s.kind == "branch" and keys and (named := keys.for_branch(s.name)) is not None:
            task = named
        tasks.append(task)
    # A task, once named, is never unnamed, so the signals still None are those before the first naming signal.
    first = next((t for t in tasks if t is not None), None)
    yield from ((t or first, s) for t, s in zip(tasks, ordered, strict=True))
