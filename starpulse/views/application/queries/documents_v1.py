"""The documents of one task or milestone as `/api/v1` reads them, each a doc of the board named by its UUID."""

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from starpulse.contracts.api.dto.v1.documents import (
    DocumentRecordV1,
    DocumentSummaryV1,
    DocumentsV1,
)
from starpulse.contracts.api.dto.v1.records import RecordsRequestV1
from starpulse.contracts.requests.filters import Term
from starpulse.views.application.queries.list_filter import list_filter, scoped
from starpulse.views.application.queries.page_tokens import NUMBERED, page_place, page_token
from starpulse.views.application.queries.record_reads_v1 import size_of, stamped
from starpulse.views.model.documents import STORED_TYPES, Parent, document_etag, target_of

if TYPE_CHECKING:  # annotation only
    from starpulse.board import NativeBoard

#: The most documents a page holds, held inside the 200 ms endpoint budget.
MAX_DOCUMENTS = 100

_SERVED_TYPES = {stored: served for served, stored in STORED_TYPES.items()}


def document_view(record: Mapping[str, Any], parent: Parent, view: str) -> DocumentSummaryV1:
    """`record` as a document of `parent`, in `view`."""
    archived_on = record["archived_on"]
    served = {
        "id": record["uuid"],
        "key": record["id"],
        "aliases": record["aliases"],
        "title": record["title"],
        "type": _SERVED_TYPES[record["type"]],
        "path": record["path"],
        "target": target_of(record),
        parent.column: parent.id,
        "createdOn": stamped(record["created_date"]),
        "updatedOn": stamped(record["updated_date"]),
        "archivedOn": archived_on,
        "createdBy": record["created_by"],
        "updatedBy": record["updated_by"],
        "etag": document_etag(record),
    }
    if view == "FULL":
        return DocumentRecordV1.model_validate(served | {"body": record["body"]})
    return DocumentSummaryV1.model_validate(served)


def list_documents(asked: RecordsRequestV1, parent: Parent, board: NativeBoard) -> DocumentsV1:
    """The page `asked` for of the documents of `parent`, by number. A page token holds for its parent and filter alone."""
    groups = [
        [Term(term.field, term.op, STORED_TYPES[term.value]) if term.field == "type" else term for term in group]
        for group in scoped(list_filter("documents", asked.filter))
    ]
    read = f"{parent.id} {asked.filter}"
    after = page_place(asked.pageToken, read, NUMBERED)[:-1] if asked.pageToken else None
    size = size_of(MAX_DOCUMENTS, asked.pageSize)
    found, total = board.docs_page([*groups, [Term(parent.column, "=", parent.id)]], after, size + 1)
    page = found[:size]
    token = page_token(page[-1][0], read) if len(found) > size else ""
    documents = [document_view(record, parent, asked.view) for _, record in page if record is not None]
    return DocumentsV1(documents=documents, nextPageToken=token, totalSize=total)
