"""What an agent tool answers of a task, which a session keeps in its history: a write what it changed, and a reader's
later read only what is new to that reader. A refusal is answered whole."""

import hashlib
import json
import threading
from collections import OrderedDict
from collections.abc import Mapping
from typing import Any, NamedTuple

lazy import httpx2

from starpulse.board.model.acceptance import resolved

__all__ = ["ReadMemory", "written"]

#: What a write says of its task beside the record: what it could not do and the rules it broke.
_BESIDE = ("warnings", "lane", "waitsOn", "unblocked", "unheld")
_SINCE = (
    "Only what changed since your last read of this task, and its open criteria. If you no longer hold that read, "
    "`view: FULL` answers all of it."
)
#: The lists a later read answers item by item, each item named by its `n`.
_NUMBERED = ("criteria", "comments")


def written(request: httpx2.Request, reply: Any) -> Any:
    """`reply` to the task write `request`, as the tool answers it: the task's key, state and new `etag` and the fields
    the write named, or for a create its key, title and state; each task of a batch's so. A session's or a move's own
    record is `reply`."""
    if not isinstance(reply, dict):
        return reply
    sent = json.loads(request.content or b"{}")
    path = request.url.path
    if "tasks" in reply:
        creates = path.endswith(":batchCreate")
        return {
            **reply,
            "tasks": [
                _answer(task, None if creates else _named(one))
                for one, task in zip(sent["requests"], reply["tasks"], strict=False)  # one task answers each request
            ],
        }
    if "key" not in reply:
        return reply
    if request.method == "DELETE":
        return _answer(reply, ["archived", *(["comments"] if request.url.params.get("reason") else [])])
    if path.endswith(":undelete"):
        return _answer(reply, ["archived"])
    return _answer(reply, None if request.method == "POST" and path.endswith("/tasks") else _named(sent))


def _named(sent: Mapping[str, Any]) -> list[str]:
    """The fields an edit's body `sent` names; a start names none."""
    return [*sent.get("changes", {}), *(["comments"] if sent.get("comment") else [])]


def _answer(task: Mapping[str, Any], changed: list[str] | None) -> dict[str, Any]:
    """The answer of a write of `task` that `changed` those fields, or of its create when None."""
    said = ("key", "title", "state") if changed is None else ("key", "state", "etag")
    return (
        {name: task.get(name) for name in said}
        | ({} if changed is None else {"changed": changed})
        | {name: task[name] for name in _BESIDE if task.get(name)}
    )


def _digest(value: Any) -> bytes:
    return hashlib.blake2b(json.dumps(value, sort_keys=True).encode(), digest_size=16).digest()


class _Read(NamedTuple):
    """A task as it stood at a reader's last read of it, as digests."""

    fields: dict[str, bytes]
    numbered: dict[str, dict[int, bytes]]


class ReadMemory:
    """Each task as it stood at each reader's last read of it, the `kept` latest of them, held in this process alone: a
    reader it does not hold, or one a restart forgot, is answered the whole task."""

    def __init__(self, kept: int = 2048) -> None:
        self._kept = kept
        self._reads: OrderedDict[tuple[str, str], _Read] = OrderedDict()
        self._lock = threading.Lock()  # calls run in threads

    def since(self, reader: str, task: dict[str, Any]) -> dict[str, Any] | None:
        """Note that `reader` read `task`, a `FULL` view with every comment, and answer its key, state and `etag`, its
        open criteria and what changed since its last read; None when no earlier read of it is held."""
        now = _Read(
            {name: _digest(value) for name, value in task.items() if name not in _NUMBERED},
            {name: {item["n"]: _digest(item) for item in task.get(name, [])} for name in _NUMBERED},
        )
        key = (reader, task["id"])
        with self._lock:
            held = self._reads.pop(key, None)
            self._reads[key] = now
            if len(self._reads) > self._kept:
                self._reads.popitem(last=False)
        return None if held is None else _since(task, held, now)


def _since(task: Mapping[str, Any], held: _Read, now: _Read) -> dict[str, Any]:
    changed = {
        name: task.get(name) for name in held.fields | now.fields if held.fields.get(name) != now.fields.get(name)
    }
    new = {
        name: [
            item for item in task.get(name, []) if held.numbered[name].get(item["n"]) != now.numbered[name][item["n"]]
        ]
        for name in _NUMBERED
    }
    # an open criterion is the work left, so it is answered whether or not it changed
    criteria = [item for item in task.get("criteria", []) if not resolved(item) or item in new["criteria"]]
    gone = sorted(held.numbered["criteria"].keys() - now.numbered["criteria"].keys())
    return (
        {name: task.get(name) for name in ("key", "state", "etag")}
        | {"sinceLastRead": _SINCE}
        | changed
        | {"criteria": criteria}
        | ({"comments": new["comments"]} if new["comments"] else {})
        | ({"removedCriteria": gone} if gone else {})
    )
