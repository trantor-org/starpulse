"""The request bodies the server accepts, for a test that holds a client's body to what the server validates."""

from collections.abc import Mapping
from typing import Any

from starpulse.contracts.api.dto.policy_definition import PolicyDocument
from starpulse.contracts.api.dto.v1_tasks import CreateRequestV1

__all__ = ["created_size", "policy_names"]


def created_size(body: Mapping[str, Any]) -> int | None:
    """The `size` a `POST /api/v1/tasks` accepts `body` with (a `ValueError` when the server would refuse it)."""
    return CreateRequestV1.model_validate(dict(body)).size


def policy_names(document: Mapping[str, Any]) -> list[str]:
    """The binding names the Admin API takes from the policy `document` (a `ValueError` when it would refuse it)."""
    return [binding.name for binding in PolicyDocument.model_validate(dict(document)).bindings]
