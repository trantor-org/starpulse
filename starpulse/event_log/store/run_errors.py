"""Why each run adapter instance cannot be read, as the Runs context writes it to `run_errors` and every reader asks."""

from typing import Literal

from sqlalchemy import Engine

#: An instance's own report that it cannot be read, or why its opt-in worker counts as down.
Kind = Literal["read", "stopped"]

#: Every row, in the order `shown` prefers them: an instance's own error (`read`) before its stopped worker (`stopped`).
#: It is also the statement a follower wakes on (`EventLog.run_on_wake`).
ROWS = "SELECT instance, kind, error FROM run_errors ORDER BY instance, kind"


def held(engine: Engine) -> list[tuple[str, Kind]]:
    """The `(instance, kind)` of each error kept."""
    with engine.connect() as db:
        return [(instance, kind) for instance, kind, _error in db.exec_driver_sql(ROWS)]


def shown(engine: Engine) -> str | None:
    """The errors as the page shows them, one for each instance, or None while there is none."""
    errors: dict[str, str] = {}
    with engine.connect() as db:
        for instance, _kind, error in db.exec_driver_sql(ROWS):
            errors.setdefault(instance, error)
    return "; ".join(f"{instance}: {error}" for instance, error in errors.items()) or None
