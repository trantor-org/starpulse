"""The `etag` of a doc and of a milestone, which a read serves and an edit is checked against."""

import posixpath
from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel
from pydantic_core import to_json

from starpulse.contracts.api.dto.requests import DocEdits, MilestoneEdits
from starpulse.event_log.readmodel.hot_sql import etag_of


def doc_etag(record: Mapping[str, Any]) -> str:
    """The etag of the doc `record`, whose folder is one a caller changes."""
    return _etag(DocEdits, {**record, "folder": posixpath.dirname(record["path"])})


def milestone_etag(record: Mapping[str, Any]) -> str:
    """The etag of the milestone `record`."""
    return _etag(MilestoneEdits, record)


def _etag(edits: type[BaseModel], held: Mapping[str, Any]) -> str:
    return etag_of(to_json([held[field] for field in edits.model_fields]))
