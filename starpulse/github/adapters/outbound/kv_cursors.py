"""`KvCursors`: the reconcile pass's cursors and ETags in the `github-reads` bucket, one JSON value per name."""

import json
import re

from starpulse.github.model.cursor import Cursor
from starpulse.github.ports.cursor import Values

__all__ = ["KvCursors", "key_of"]

_UNSAFE = re.compile(r"[^A-Za-z0-9_./-]")


def key_of(name: str) -> str:
    """The bucket key of a cursor name: a character a key cannot hold (`:`, `=`) becomes `=` and its code in hex."""
    return _UNSAFE.sub(lambda m: f"={ord(m[0]):04x}", name)


class KvCursors:
    """One `Cursor` for each name, as `SqlCursors` kept them in `github_reconcile_state`."""

    def __init__(self, bucket: Values) -> None:
        self._bucket = bucket

    def get(self, name: str) -> Cursor | None:
        raw = self._bucket.get(key_of(name))
        if raw is None:
            return None
        row = json.loads(raw)
        return Cursor(row["cursor"], row["etag"])

    def put(self, name: str, cursor: Cursor) -> None:
        self._bucket.put(key_of(name), json.dumps({"cursor": cursor.value, "etag": cursor.etag}).encode())
