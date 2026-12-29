"""A StarPulse server over a native board of seeded task files, for a test of a client that reads or writes through its API."""

from collections.abc import Callable, Generator, Iterable, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any, NamedTuple

import yaml

from starpulse.board import NativeBoard
from starpulse.contracts.values.state_values import Lane, Role
from starpulse.event_log.store.policy_registry import PolicyRegistry
from starpulse.harness.model.harness import DOCUMENT as HARNESS
from starpulse.machine_engine.model.board_lanes import board_machine
from starpulse.machine_engine.model.state_roles import StateRoles
from starpulse.runtime.adapter_kit.kit import serve, url
from starpulse.runtime.adapter_kit.parts import import_board
from starpulse.runtime.adapter_kit.placed import Placed

__all__ = ["LANES", "Served", "served_board", "served_policies"]

#: The lanes of the served board's machine, in order.
LANES = ("Ready", "In Progress", "Done")  # lane-rule: the scratch board's lanes
_ROLES = StateRoles(  # lane-rule: their roles
    {Lane.READY: Lane.READY, Lane.IN_PROGRESS: Role.WORKING, Lane.DONE: Lane.DONE},
    {},
    meanings={Lane.READY: Lane.READY, Role.WORKING: Role.WORKING},
    finals=(Lane.DONE,),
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
def served_board(
    base: Path, tasks: Iterable[Mapping[str, Any]] = (), *, writers: Mapping[str, str] | None = None, **services: Any
) -> Generator[Served]:
    """Serve a native board in `base` that holds a task for each of `tasks`, each its front matter (`id`, `status`, `assignee`, ...).

    The machine has the lanes in `LANES`, and `writers` names the one actor that sends an event of it. The caller points
    its client at `address`. `services` are the `Services` fields but the policy store, which is the board's own and
    holds its kind and type lists.
    """
    built = NativeBoard({}, base)
    for front in tasks:
        _task_file(base, front)
    declared = {event: [{"actor": actor, "trigger": ""}] for event, actor in (writers or {}).items()}
    machines = {"board": {**board_machine(LANES), "writers": declared}}
    placed = Placed(machines)
    feed = placed.draw(roles=_ROLES, machines=machines)
    import_board(built, placed.log)
    built.start(feed, "test", placed.log)
    placed.fold()
    with serve(base, feed, built, policy_registry=PolicyRegistry(placed.log.engine), **services) as server:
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
