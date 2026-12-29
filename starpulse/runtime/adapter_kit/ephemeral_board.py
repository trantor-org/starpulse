"""An ephemeral board: tasks written through StarPulse's write seam, and the records StarPulse reads back.

A downstream project builds the board its tests or evaluations run against with `ephemeral_board(seeds)` instead of
keeping a board harness of its own. It is `write_instance` over a scratch config, so every Guard, the machine and the
Board's validation judge a seed as they judge a served board's write, and each record is what a served board holds of the
task: `id`, `key`, `title`, `state`, `labels`, `description` and `criteria`.
"""

import tempfile
from collections.abc import Generator, Iterable, Mapping
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from starpulse.runtime.adapter_kit.write_instance import WriteInstance, write_instance
from starpulse.runtime.config.file import SETTINGS, settings_file

__all__ = ["EphemeralBoard", "EphemeralBoardError", "TaskSeed", "ephemeral_board"]

#: The description a seed with none of its own is created from.
DEFAULT_DESCRIPTION = """## Outcome

A seeded task exists.

## Why

A test or evaluation needs a task on a board.

## Current State

The board holds no such task.

## Scope

- Open the seeded task

## Out of Scope

- Anything beyond the seed

## Blast Radius

reach 0 · data 0 · undo 0 · detect 0. A scratch board.

## Stop Conditions

- The board refuses the seed: report the reason"""
#: The one criterion a seed holds when it names none: a create takes at least one.
DEFAULT_CRITERIA = ("The seeded task is open.",)

#: The config a board with no settings file of its own is served from: the default machine, the board at `board/`.
DEFAULT_CONFIG = '[board]\npath = "../board"\n'


class EphemeralBoardError(RuntimeError):
    """A seed the board refused, or a record it could not read; carries the board's reason."""


@dataclass(frozen=True)
class TaskSeed:
    """One task to open: its title and, optionally, its description, criteria (one default) and labels.

    `description` is the Markdown a create takes (`DEFAULT_DESCRIPTION` when none). `fields` is any other field of the
    `POST /api/v1/tasks` body (`{"status": "ready"}`).
    """

    title: str
    description: str | None = None
    criteria: tuple[str, ...] = DEFAULT_CRITERIA
    labels: tuple[str, ...] = ()
    fields: Mapping[str, Any] = field(default_factory=dict)

    def body(self) -> dict[str, Any]:
        lists = {"acceptanceCriteria": list(self.criteria), "labels": list(self.labels)}
        cell = {"kind": "execute", "size": 2}  # a create names both
        return {"description": self.description or DEFAULT_DESCRIPTION, **cell, **lists, **self.fields}


@dataclass(frozen=True)
class EphemeralBoard:
    """A running board: its write instance, and the record of each seed in the order the seeds were given."""

    instance: WriteInstance
    records: tuple[dict, ...]

    def record(self, task: str) -> dict:
        """The task's record as the board holds it now, after any write sent through `instance`."""
        return _read(self.instance, task)


def _read(instance: WriteInstance, task: str) -> dict:
    instance.settle()  # fold the write now so the read sees it
    if (record := instance.read(task)) is None:
        raise EphemeralBoardError(f"the board holds no task {task}")
    return record


def _open(instance: WriteInstance, seed: TaskSeed) -> dict:
    status, reply = instance.create(seed.title, **seed.body())
    if status != 201:
        raise EphemeralBoardError(f"{seed.title!r} refused, HTTP {status}: {reply.get('error')}")
    return _read(instance, reply["task"])


@contextmanager
def ephemeral_board(seeds: Iterable[TaskSeed | str], base: Path | None = None) -> Generator[EphemeralBoard]:
    """Open a task per seed on a scratch board and serve it for the block; a bare string is a title.

    With no `base` the board lives in a temporary directory removed at the block's end. A `base` is kept: its
    `.starpulse/starpulse.toml` configures the board, else `DEFAULT_CONFIG` is written there, and the board folder stays after the
    block. A task is held in the History alone, so the folder holds no task file.
    """
    with ExitStack() as stack:
        if base is None:
            base = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        if settings_file(base) is None:
            (base / SETTINGS).parent.mkdir(parents=True, exist_ok=True)
            (base / SETTINGS).write_text(DEFAULT_CONFIG)
        instance = stack.enter_context(write_instance(base))
        opened = tuple(_open(instance, TaskSeed(seed) if isinstance(seed, str) else seed) for seed in seeds)
        yield EphemeralBoard(instance, opened)
