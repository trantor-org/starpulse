"""A StarPulse server over a native board of seeded task files, for a test of a client that reads or writes through its API."""

from collections.abc import Callable, Generator, Iterable, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any, NamedTuple

import yaml

from starpulse.board.adapters import native
from starpulse.board.adapters.task_files import import_task_files
from starpulse.event_log import latest
from starpulse.event_log.store.policy_registry import PolicyRegistry
from starpulse.harness.model.harness import DOCUMENT as HARNESS
from starpulse.machine_engine.model.board_lanes import board_machine
from starpulse.machine_engine.model.state_roles import StateRoles
from starpulse.runtime.adapter_kit import serve, url
from starpulse.runtime.placed import Placed
from starpulse.testing.bridge.bucket import FakeBucket

__all__ = ["LANES", "Served", "served_board", "served_policies"]

#: The lanes of the served board's machine, in order.
LANES = ("Ready", "In Progress", "Done")  # lane-rule: the scratch board's lanes
_ROLES = StateRoles(  # lane-rule: their roles
    {"ready": "ready", "in_progress": "working", "done": "done"},
    {},
    meanings={"ready": "ready", "working": "working"},
    finals=("done",),
)


class Served(NamedTuple):
    """A running server: its `address`, and `settle()`, which folds the writes made so far and publishes the tasks they changed."""

    address: str
    settle: Callable[[], object]


def _task_file(base: Path, front: Mapping[str, Any]) -> None:
    path = base / ".starpulse" / "board" / "tasks" / f"{front['id']} - Title.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = yaml.safe_dump({"title": "Title", **front}, sort_keys=False)
    path.write_text(f"---\n{lines}---\n\nWork.\n")


@contextmanager
def served_board(base: Path, tasks: Iterable[Mapping[str, Any]] = (), **services: Any) -> Generator[Served]:
    """Serve a native board in `base` that holds a task for each of `tasks`, each its front matter (`id`, `status`, `assignee`, ...).

    The machine has the lanes in `LANES`. The caller points its client at `address`. The server keeps the latest session rows
    in memory, as a process that never reached NATS has no bucket for them. `services` are the `Services` fields.
    """
    latest.use(FakeBucket)
    built = native.NativeBoard({}, base)
    for front in tasks:
        _task_file(base, front)
    machines = {"board": board_machine(LANES)}
    placed = Placed(machines)
    feed = placed.draw(roles=_ROLES, machines=machines)
    import_task_files(Path(built.source), placed.log.engine)
    built.start(feed, "test", placed.log)
    placed.fold()
    with serve(base, feed, built, **services) as server:
        yield Served(url(server, ""), lambda: (placed.fold(), feed.follow_read_model(), server.folded(30)))


@contextmanager
def served_policies(base: Path) -> Generator[Served]:
    """Serve an empty board in `base` that accepts policies through the Admin API, validated against the harness machine."""
    machines = {"board": board_machine(LANES)}
    placed = Placed(machines)
    with serve(
        base,
        placed.draw(roles=_ROLES, machines=machines),
        documents=lambda: {"harness": HARNESS},
        policy_registry=PolicyRegistry(placed.log.engine),
    ) as server:
        yield Served(url(server, ""), lambda: placed.fold())
