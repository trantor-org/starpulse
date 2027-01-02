"""A document of a task or milestone as its write and its read both know it: its parent, its types, its target and
etag, and the doc of the board it is."""

import posixpath
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, NamedTuple, get_args

from starpulse.contracts.api.dto.errors import NotHere
from starpulse.contracts.api.dto.v1.documents import DocumentType
from starpulse.event_log.readmodel.hot_sql import etag_over

if TYPE_CHECKING:  # annotation only
    from starpulse.board import NativeBoard

#: Each document type by the type its doc is stored with.
STORED_TYPES: dict[str, str] = dict(
    zip(get_args(DocumentType), ("specification", "postmortem", "reference", "other"), strict=True)
)


class Parent(NamedTuple):
    """The task or milestone a document belongs to."""

    kind: str
    key: str
    id: str

    @property
    def column(self) -> str:
        return f"{self.kind}Id"


def target_of(record: Mapping[str, Any]) -> dict[str, str] | None:
    """What the doc `record` cites, None for one that is no reference."""
    held = {"path": "target_path", "url": "target_url", "documentId": "target_document_id"}
    return next(({name: record[column]} for name, column in held.items() if record[column]), None)


def document_etag(record: Mapping[str, Any]) -> str:
    """The etag of the doc `record` over the fields an edit of a document changes."""
    return etag_over([record["title"], record["body"], posixpath.dirname(record["path"]), target_of(record)])


def held_document(board: NativeBoard, parent: Parent, ref: str) -> Mapping[str, Any]:
    """The record of the document `ref` names under `parent`; raises a 404 for none, or one of another parent."""
    if (record := board.read_doc(ref)) is None or record[parent.column] != parent.id:
        raise NotHere(noun="document", ref=ref).refused()
    return record
