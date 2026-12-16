"""The request bodies the server accepts, for a test that holds a client's body to what the server validates."""

import urllib.parse
from collections.abc import Mapping
from typing import Any

from starpulse.contracts.api.dto.policy_definition import PolicyDocument
from starpulse.contracts.api.dto.requests import CreateRequest, TaskListRequest

__all__ = ["created_size", "listed", "policy_names"]


def created_size(body: Mapping[str, Any]) -> int | None:
    """The `size` a `POST /api/tasks` accepts `body` with (a `ValueError` when the server would refuse it)."""
    return CreateRequest.model_validate(dict(body)).size


def listed(query: str) -> tuple[int, list[str]]:
    """The `limit` and the `state` filter the task list takes from `query` (a `ValueError` when the server would refuse it)."""
    asked = TaskListRequest.model_validate(dict(urllib.parse.parse_qsl(query, keep_blank_values=True)))
    return asked.limit, str(asked.state or "").split(",")


def policy_names(document: Mapping[str, Any]) -> list[str]:
    """The binding names the Admin API takes from the policy `document` (a `ValueError` when it would refuse it)."""
    return [binding.name for binding in PolicyDocument.model_validate(dict(document)).bindings]
