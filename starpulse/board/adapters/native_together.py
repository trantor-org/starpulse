"""The writes of a batch of task edits made as one, so a refused one keeps none of them: one transaction, or, in a
process that routes to the store's writer, one `WriteTogether` of what the edits would each have sent. An edit of such a
batch is composed from the committed rows, so it reads nothing an earlier one of the batch writes."""

import contextlib
from collections.abc import Generator
from typing import Any

from starpulse.board.adapters.task_history import TaskHistory
from starpulse.board.adapters.task_view import TaskView
from starpulse.event_log.machines import held as held_reads
from starpulse.event_log.writer import client
from starpulse.event_log.writer.writes import Write, WriteTogether


class Unmade(Exception):
    """The store's writer refused a write of the batch's request `request`, so none of the batch landed: `refused` is the
    wait it refuses, or `invalid` why it refuses the write."""

    def __init__(self, request: int, refused: dict[str, Any] | None, invalid: dict[str, Any] | None) -> None:
        super().__init__(request)
        self.request, self.refused, self.invalid = request, refused, invalid


class Together:
    """One batch as it is composed, request by request."""

    def __init__(self, held: list[Write]) -> None:
        self._held = held
        self._requests: list[int] = []  # the request each held write is of
        #: The lane rules each request's writes broke and landed with, as the writer judged them.
        self.warnings: dict[int, list[str]] = {}

    @contextlib.contextmanager
    def composing(self, at: int) -> Generator[None]:
        """The block that writes the request at `at`."""
        before = len(self._held)
        yield
        self._requests += [at] * (len(self._held) - before)

    def send(self, database: str | None) -> None:
        """Have the writer of `database` make every held write; raises `Unmade` for the first it refuses."""
        if (answer := client.send(database, WriteTogether.of(self._held))) is None:
            raise client.WriteFailed("no writer holds the store")
        if "at" in answer:
            raise Unmade(self._requests[answer["at"]], answer.get("refused"), answer.get("invalid"))
        for request, made in zip(self._requests, answer["answers"], strict=True):
            if isinstance(made, dict):
                self.warnings.setdefault(request, []).extend(made.get("warnings", []))


@contextlib.contextmanager
def together(history: TaskHistory, view: TaskView, *, routed: bool) -> Generator[Together]:
    """A block whose task edits, each `composing` the request it is of, land as one as the block ends; one that raises
    lands nothing. `routed` says the store's writer makes this process's writes."""
    if not routed:
        with history.writing():
            yield Together([])
        return
    with client.holding() as held:
        batch = Together(held)
        yield batch
    if held:
        engine = history.engine
        assert engine is not None
        batch.send(engine.url.database)
        held_reads.drop(engine)
        view.release()
    for step in held.then:  # what follows a write reads its row, so it waits for the batch to land
        step()
