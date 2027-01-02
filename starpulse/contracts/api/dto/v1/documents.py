"""A task's and a milestone's documents as `/api/v1` takes and answers them."""

from typing import Any, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, ConfigDict, Field, GetJsonSchemaHandler, JsonValue, model_validator
from pydantic.json_schema import JsonSchemaValue
from pydantic_core import CoreSchema

from starpulse.contracts.api._base import _Api, _Request

DocumentType = Literal["SPEC", "POSTMORTEM", "REFERENCE", "OTHER"]

_PARENT_MEANING = "The immutable UUID of the {0} this document belongs to, taken from the path at creation; absent for other documents."
_TYPE_MEANING = (
    "The document type, a fixed schema enum: SPEC (a milestone's spec), POSTMORTEM (milestone only), "
    "REFERENCE (a path, URL or document UUID) or OTHER (owner-scoped working notes and other working content). "
    "These are not validation-profile values. OUTPUT_ONLY: set when the document is created."
)
_CREATE_TYPE_MEANING = (
    "The document type, a fixed schema enum: SPEC (a milestone's spec), POSTMORTEM (milestone only), "
    "REFERENCE (a path, URL or document UUID) or OTHER (owner-scoped working notes and other working content)."
)
_TARGET_SENT = "For a REFERENCE, exactly one of {path}, {url} or {documentId}"

_DOCUMENT = (
    "A Document: one of SPEC, POSTMORTEM, REFERENCE or OTHER. Each document has exactly one parent, a task or a "
    "milestone, set when the document is created and never changed afterwards, like a comment. The documents table "
    "stores the document's UUID, its parent and the path of its content file. A document of a milestone belongs to that "
    "milestone, not to each of its tasks. A REFERENCE can cite a file outside this API, such as a README in a code "
    "repository. Each citing parent has its own REFERENCE documents; equal targets under different parents are not "
    "deduplicated. A parent that cites another board document has a REFERENCE whose target is that document's UUID."
)


def _target_variant(title: str, field: str, schema: dict[str, Any]) -> dict[str, Any]:
    return {
        "title": title,
        "type": "object",
        "properties": {field: schema},
        "required": [field],
        "additionalProperties": False,
    }


_TARGET_SCHEMA: dict[str, Any] = {
    "title": "DocumentReferenceTargetV1",
    "description": "What a REFERENCE cites: exactly one of a file path, a URL, or another document's UUID. A document "
    "is cited by its UUID, so the citation survives renaming and moving. Deleting or archiving a REFERENCE never "
    "deletes or archives its target.",
    "oneOf": [
        _target_variant(
            "File path",
            "path",
            {
                "type": "string",
                "minLength": 1,
                "description": "A file path, such as a README in a code repository.",
            },
        ),
        _target_variant("URL", "url", {"type": "string", "format": "uri", "minLength": 1, "description": "A URL."}),
        _target_variant(
            "Document",
            "documentId",
            {
                "type": "string",
                "format": "uuid",
                "description": "The UUID of an existing document, other than this REFERENCE, that the REFERENCE cites.",
            },
        ),
    ],
}


class DocumentReferenceTargetV1(_Request):
    path: str | None = None
    url: str | None = None
    documentId: UUID | None = None

    @classmethod
    def __get_pydantic_json_schema__(cls, schema: CoreSchema, handler: GetJsonSchemaHandler) -> JsonSchemaValue:
        return _TARGET_SCHEMA

    @model_validator(mode="after")  # noqa: V105 -- pydantic runs it
    def _cites_one(self) -> Self:
        # a read builds this model too, so a write's checks of the value itself are the write's
        if len(self.model_fields_set) != 1 or next(iter(self.model_dump(exclude_none=True)), None) is None:
            raise ValueError("a reference cites exactly one of path, url and documentId")
        return self


def _read_only(description: str, default: Any = ...) -> Any:
    return Field(default, description=description, json_schema_extra={"readOnly": True})


def _absent(description: str, **schema: Any) -> Any:
    """A field an answer leaves out rather than holds as null: its schema shows no default."""
    return Field(default_factory=lambda: None, description=description, json_schema_extra=schema)


_ONE_PARENT: list[JsonValue] = [
    {"required": ["taskId"], "not": {"required": ["milestoneId"]}},
    {"required": ["milestoneId"], "not": {"required": ["taskId"]}},
]


class DocumentSummaryV1(_Api):
    model_config = ConfigDict(
        json_schema_extra={"description": f"The `BASIC` view of a document. {_DOCUMENT}", "oneOf": _ONE_PARENT}
    )

    id: str = Field(description="The record's immutable UUID.", json_schema_extra={"format": "uuid"})
    key: str = Field(description="The mutable key it is filed under, such as document-7.")
    aliases: list[str] = Field(
        [], description="The keys it had before a rename, each of which still finds it; empty when it had none."
    )
    title: str = Field(description="Its one-line name.")
    type: DocumentType = _read_only(_TYPE_MEANING)
    milestoneId: str = _absent(_PARENT_MEANING.format("milestone"), format="uuid", readOnly=True)
    taskId: str = _absent(_PARENT_MEANING.format("task"), format="uuid", readOnly=True)
    createdOn: AwareDatetime | None = Field(description="When it was filed; null when no time was kept.")
    updatedOn: AwareDatetime | None = Field(description="When it was last written; null when no time was kept.")
    path: str = _read_only(
        "The server-set path, relative to the board's folder, of the file holding the document's current content, such "
        "as specifications/orders-list-paging.md."
    )
    target: DocumentReferenceTargetV1 | None = Field(
        None,
        description="What a REFERENCE cites: {path}, {url} or {documentId}; null for other types. Deleting the "
        "REFERENCE never deletes the target.",
    )
    body: str = Field(default_factory=str)
    archivedOn: AwareDatetime | None = _read_only(
        "When it was archived; null while unarchived or when no archive time was recorded.", None
    )
    createdBy: str = _read_only("Who filed it; empty when nobody was recorded.", "")
    updatedBy: str = _read_only("Who last wrote it; empty when nobody was recorded.", "")
    etag: str = _read_only("Covers the fields a caller can edit.", "")


class DocumentRecordV1(DocumentSummaryV1):
    model_config = ConfigDict(
        json_schema_extra={
            "description": f"The `FULL` view of a document: the summary and its body. {_DOCUMENT}",
            "oneOf": _ONE_PARENT,
        }
    )

    body: str = Field(
        description="Its text, in Markdown; empty when it has none. Empty for a REFERENCE, which cites its target instead."
    )


class DocumentsV1(_Api):
    documents: list[DocumentRecordV1 | DocumentSummaryV1] = Field(
        description="This page's documents, each in the view asked for; empty when the filter keeps none."
    )
    nextPageToken: str = Field(description="Empty on the last page.")
    totalSize: int = Field(description="How many documents the filter keeps, over every page.")


class DocumentCreateRequestV1(_Request):
    model_config = ConfigDict(
        json_schema_extra={
            "description": "Create a document of type SPEC, POSTMORTEM, REFERENCE or OTHER under the task or milestone "
            "named by the path. The server sets the parent from the path, as with comments, and it cannot be changed "
            "later. A SPEC or POSTMORTEM belongs only to a milestone; creating either under a task is refused. A "
            "milestone has at most one SPEC, enforced by the deployment's validation policy. A REFERENCE needs target, which is exactly one of {path}, {url} or {documentId}; a "
            "documentId must name an existing document. Each citing parent has its own REFERENCE documents; equal "
            "targets under different parents are not deduplicated. A parent that cites another board document has a "
            "REFERENCE whose target is that document's UUID."
        }
    )

    title: str
    type: DocumentType = Field(description=_CREATE_TYPE_MEANING)
    folder: str | None = None
    body: str | None = None
    extension: str | None = None
    target: DocumentReferenceTargetV1 = _absent(f"{_TARGET_SENT}. Required for REFERENCE and refused for other types.")

    @model_validator(mode="after")  # noqa: V105 -- pydantic runs it
    def _suits_its_type(self) -> Self:
        if self.type == "REFERENCE":
            if self.target is None:
                raise ValueError("a REFERENCE needs a target")
            if self.body:
                raise ValueError("a REFERENCE has no body")
        elif self.target is not None:
            raise ValueError("only a REFERENCE has a target")
        return self


class DocumentEdits(_Request):
    model_config = ConfigDict(
        json_schema_extra={
            "description": "The fields an edit of a document changes; a folder moves the document there. A body sent "
            "replaces the content; no reason is required. The parent task or milestone cannot be changed."
        }
    )

    title: str = None  # ty: ignore[invalid-assignment]  # absent, never null
    body: str = None  # ty: ignore[invalid-assignment]
    folder: str = None  # ty: ignore[invalid-assignment]
    target: DocumentReferenceTargetV1 = _absent(f"{_TARGET_SENT}; the value sent becomes the whole target.")


class DocumentPatchRequestV1(_Request):
    model_config = ConfigDict(
        json_schema_extra={
            "description": "`PATCH /api/v1/tasks/{taskId}/documents/{documentId} or PATCH "
            "/api/v1/milestones/{milestoneId}/documents/{documentId}`: write the `fields` named, over the `etag` read."
        }
    )

    etag: str = Field(description="The etag the caller read; 409 ABORTED when the record changed since.")
    fields: DocumentEdits
