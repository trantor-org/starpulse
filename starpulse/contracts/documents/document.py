"""The one Document model: every field a `documents` row carries about a doc file, typed once.

A document is a file of any type that exactly one task or one milestone owns: `task_id` and `milestone_id` name the task's
or milestone's UUID, one of them set. `tests/unit/contracts/test_task_model.py` fails on a column the model does not define.
"""

from datetime import datetime

from pydantic import BaseModel, ConfigDict

from starpulse.contracts.documents.doc_types import DocType

__all__ = ["ALIASES", "EXTRA", "FORMS", "Document"]


class Document(BaseModel):
    """A doc file as the store holds it: where it is, what it is called and what type it is, and its owner."""

    model_config = ConfigDict(extra="forbid")

    id: str
    #: The doc's id as its front matter and its paths name it, `doc-N`; an archived doc may share it.
    key: str
    #: Relative to the board's root: `docs/specs/doc-1 - x.md`, or `archive/docs/...` once archived.
    path: str
    title: str
    type: DocType
    #: A Markdown doc's UUID and former ids, space-separated; None until a start reads them.
    names: str | None = None
    task_id: str | None = None
    milestone_id: str | None = None
    #: What a `reference` cites, exactly one of the three; every one None for another type.
    target_path: str | None = None
    target_url: str | None = None
    target_document_id: str | None = None
    #: The retry key the doc's create was sent under; None for none.
    request_key: str | None = None
    archived_on: datetime | None = None
    archive_reason: str | None = None
    created_by: str = ""
    updated_by: str = ""


#: Per surface, each name it gives a field other than its canonical one: none yet.
ALIASES: dict[str, dict[str, str]] = {}

#: Per surface, the fields it holds that are not document data: none yet.
EXTRA: dict[str, frozenset[str]] = {}

#: Per surface, the fields it takes in another form than the record holds them in: none yet.
FORMS: dict[str, frozenset[str]] = {}
