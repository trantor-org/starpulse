"""A write instance: the board of a config file served with its write routes, so a test writes tasks through StarPulse.

It is StarPulse's own assembly (`assembled`) over the config, so every Guard, the machine and the Board's validation
judge a test's write as they judge a served board's. The History a read
model over a temporary database folds holds each task, `serve` gives the feed over it its write routes, and `create`,
`edit` and `read` send to those routes over HTTP, as any client of the board does.
"""

import os
import tempfile
from collections.abc import Callable, Generator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from starpulse.agent_tools.client import api_client
from starpulse.agent_tools.serving.openapi_tools import writer_of
from starpulse.board.adapters.native.board import board_folder
from starpulse.board.model.view import AGENT
from starpulse.event_log.wakes.wake import StopEvent
from starpulse.runtime.adapter_kit.placed import Placed, assembled
from starpulse.runtime.adapter_kit.serve_kit import FOLDED_WITHIN_S, serve, url
from starpulse.runtime.config.file import settings_path
from starpulse.runtime.config.loading import load

__all__ = ["WriteInstance", "write_instance"]

#: How long a stopped instance waits for the feed's threads to end.
PLACED_WITHIN_S = 5.0


@dataclass(frozen=True)
class WriteInstance:
    """A running write instance: the board it writes, where it listens, and its writes and reads."""

    board: Path
    url: str
    folded: Callable[[float], bool] = field(compare=False, repr=False)
    placed: Placed | None = field(default=None, compare=False, repr=False)

    def settle(self) -> None:
        """Fold the History appended so far, and wait for the Board writer to fold it into the snapshot a read is served from."""
        self._fold()
        if not self.folded(FOLDED_WITHIN_S):
            raise TimeoutError(f"the Board writer folded no change in {FOLDED_WITHIN_S} s")

    def _fold(self) -> None:
        if self.placed is not None:
            self.placed.fold()

    def create(self, title: str, **fields: Any) -> tuple[int, dict[str, Any]]:
        """Create a task as an agent (`POST /api/v1/tasks`): the status, and the reply naming the `task` or the `error`."""
        return self._write(api_client.post, "/api/v1/tasks", {"title": title, **fields})

    def edit(self, task: str, changes: Mapping[str, Any], etag: str) -> tuple[int, dict[str, Any]]:
        """Change `task`'s fields as an agent (`PATCH /api/v1/tasks/{id}`) over the `etag` it was read at: the status and
        the reply."""
        return self._write(api_client.patch, f"/api/v1/tasks/{task}", {"changes": dict(changes), "etag": etag})

    def read(self, task: str) -> dict[str, Any] | None:
        """The task as the Board holds it, or None when it holds none; `settle` first to see a write just made."""
        found = api_client.get_task(self.url, task)
        if found is None:
            return None
        return {
            "id": found["key"],  # the name a caller writes the task by; the read's own `id` is its uuid
            **{field: found[field] for field in ("key", "title", "state", "labels", "description", "etag")},
            "criteria": [{"text": item["text"], "checked": item["checked"]} for item in found["criteria"]],
        }

    def _write(
        self, send: Callable[..., tuple[int, dict[str, Any]]], path: str, fields: dict[str, Any]
    ) -> tuple[int, dict[str, Any]]:
        body = {**fields, "actor": AGENT, **writer_of(os.environ)}
        status, reply = api_client.send_keyed(self.url, path, body, send_once=send)
        self._fold()  # the write is History the feed reads once folded
        return status, {**reply, "task": reply["key"]} if status < 300 else {"error": api_client.said(reply)}


@contextmanager
def write_instance(base: Path, config_file: str | None = None) -> Generator[WriteInstance]:
    """Serve the write routes over the board `base / config_file` names, the project `base`'s settings file by default,
    until the `with` block ends. The config's relative paths are read from its file's folder."""
    path = base / config_file if config_file else settings_path(base)
    config = load(path)
    board = board_folder(config.board, path.parent)
    stream, feed, placed = assembled(config, path.parent)
    stop = StopEvent()
    placed.follow(stop)
    feed.ready.set()
    stream.start(feed, "write-instance", placed.log)
    try:
        # no write or read asks for the OpenAPI document, and building it costs about 2 s an instance
        with (
            tempfile.TemporaryDirectory() as scratch,
            serve(Path(scratch), feed, stream, prerenders_document=False) as server,
        ):
            yield WriteInstance(board, url(server, ""), server.folded, placed)
    finally:
        stop.set()
        feed.stop(PLACED_WITHIN_S)
