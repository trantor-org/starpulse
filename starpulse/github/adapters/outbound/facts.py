"""Where a webhook payload names the commit or thing it is about."""

from typing import Any

__all__ = ["SUBJECT_PATHS", "dig"]

#: Where each event's body names the commit or thing it is about.
SUBJECT_PATHS: dict[str, tuple[str, ...]] = {
    "pull_request": ("pull_request", "head", "sha"),
    "push": ("after",),
    "check_run": ("check_run", "head_sha"),
    "check_suite": ("check_suite", "head_sha"),
    "merge_group": ("merge_group", "head_sha"),
    "workflow_job": ("workflow_job", "id"),
    "pull_request_review": ("review", "id"),
    "pull_request_review_comment": ("comment", "id"),
    "deployment_status": ("deployment", "sha"),
    "status": ("sha",),
}  # fmt: skip


def dig(payload: Any, path: tuple[str, ...]) -> str:
    if not path:
        return ""
    for key in path:
        if not isinstance(payload, dict):
            return ""
        payload = payload.get(key, "")
    return str(payload)
