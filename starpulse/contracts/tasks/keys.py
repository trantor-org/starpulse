"""The task key an adapter declares. It imports no model library, so a board load builds it without `pydantic`;
`starpulse.contracts` re-exports it beside the models."""

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class TaskKeys:
    """How one adapter names its tasks, and which branch belongs to which task."""

    #: Matches a whole task key, e.g. `PROJ-45` or `ENG-123`.
    key: re.Pattern[str]
    #: Matches a branch name, bare or under `refs/heads/`; group 1 is the key, or what `key_format` wraps into it.
    branch: re.Pattern[str]
    #: Wraps group 1 of `branch` into the key: `PROJ-{}` turns the `45` of `feature/proj-45-x` into `PROJ-45`.
    key_format: str = "{}"
    #: The board's `task_prefix` when the scheme is a native board's (`TASK` in `TASK-45`); empty for another adapter's.
    prefix: str = ""

    def matches(self, task: str) -> bool:
        """Whether `task` is a whole key of this scheme."""
        return self.key.fullmatch(task) is not None

    def for_branch(self, ref: str | None) -> str | None:
        """The task key a branch names, or None for a branch that names no task."""
        match = self.branch.match(ref) if ref else None
        return self.key_format.format(match[1]) if match else None

    def canonical(self, task: str) -> str:
        """`task` spelled as this scheme names it (`task-45` is `TASK-45` under a `TASK-{}` format); text that is no
        key, or that no branch pattern reads, comes back as it was."""
        return self.for_branch(task) or task


#: The prefix a native board without a `task_prefix` names its tasks by.
DEFAULT_PREFIX = "task"

#: A key's number: any leading zeros, then the at most 18 digits the store's integer column holds.
_ZEROS, _DIGITS, _SUFFIX = "0*", "(?:0|[1-9][0-9]{0,17})", r"(?:\.[0-9]+)*"
_PARTS = re.compile(rf"(.+)-({_ZEROS})({_DIGITS})({_SUFFIX})")


def key_parts(key: str) -> dict[str, str | int]:
    """The `tasks` columns that store `key`: `TASK-012.1` is the label `TASK`, the zeros `0`, the number 12 and the
    suffix `.1`."""
    if (found := _PARTS.fullmatch(key)) is None:
        raise ValueError(f"{key!r} is not a task key: <label>-<number>, with .<number> for each subtask level")
    label, zeros, number, suffix = found.groups()
    return {"key_label": label, "key_zeros": zeros, "key_number": int(number), "key_suffix": suffix}


def reply_key_parts(key: str | None) -> dict[str, str | int | None]:
    """The parts of a task's `key` under the names a reply sends them, each None for the `key` None of no task."""
    held = key_parts(key) if key is not None else {}
    return {
        "keyLabel": held.get("key_label"),
        "keyZeros": held.get("key_zeros"),
        "keyNumber": held.get("key_number"),
        "keySuffix": held.get("key_suffix"),
    }


def native_keys(prefix: str = DEFAULT_PREFIX) -> TaskKeys:
    """Task keys `<prefix>-N` (and subtasks `<prefix>-N.M`) and the branches that name them, read in any case and
    named in the case of `prefix`."""
    number = _ZEROS + _DIGITS + _SUFFIX
    head = re.escape(prefix)
    return TaskKeys(
        key=re.compile(rf"{head}-{number}", re.I),
        branch=re.compile(rf"(?:refs/heads/)?(?:[^/]+/)*?{head}-({number})(?=$|[-_/])", re.I),
        key_format=prefix.replace("{", "{{").replace("}", "}}") + "-{}",
        prefix=prefix,
    )
