"""Outbound runs adapters, one module per scheduler."""

from starpulse.contracts.adapters import RunStatus
from starpulse.contracts.task_keys import TaskKeys, native_keys


def keys_of(runs: object) -> TaskKeys:
    """How the board `runs` reports to names its tasks, else a native board's default."""
    return getattr(runs, "keys", None) or native_keys()


def node(name: str, depends: list[str], status: RunStatus, raw: str | None = None) -> dict:
    """A graph node of a `Dag` for an engine that declares no phase kind, precondition, lock or history."""
    return {"name": name, "depends": depends, "status": status, "raw": raw, "kind": None, "precondition": None, "lock": None, "last": []}


class Unreported:
    """A runs sink that drops what it is given, for a one-off read that reports nowhere."""

    def set_dags(self, *args: object) -> None:
        return
