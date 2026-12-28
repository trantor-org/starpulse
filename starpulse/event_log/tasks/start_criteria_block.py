"""The legacy `## Start Criteria` block of a task description, read as Start Criteria entries."""

import re
from typing import Any

import yaml

from starpulse.contracts.values.task_values import CriteriaKind
from starpulse.yaml_load import load_yaml

_SECTION = re.compile(r"^## Start Criteria\s*$(.*?)(?=^## |\Z)", re.MULTILINE | re.DOTALL)
_FENCE = re.compile(r"```ya?ml\s*\n(.*?)^[ \t]*```[ \t\r]*$", re.DOTALL | re.MULTILINE)

RETIRED = "retired: kept as file text, never as Events"


def _declared(description: str) -> list[dict[str, Any]]:
    """The mappings of the description's legacy `start_criteria` block that carry an id, as written. No section, fence or
    key is no block, and a block that is not valid YAML is none."""
    section = _SECTION.search(description)
    fenced = _FENCE.search(section.group(1)) if section else None
    try:
        parsed = load_yaml(fenced.group(1)) if fenced else None
    except yaml.YAMLError:
        return []
    listed = parsed.get("start_criteria") if isinstance(parsed, dict) else None
    entries = listed if isinstance(listed, list) else []
    return [raw for raw in entries if isinstance(raw, dict) and raw.get("id")]


def _holds(entry: dict[str, Any]) -> bool:
    from pydantic import TypeAdapter, ValidationError  # noqa: PLC0415 -- importing the board loads no pydantic

    from starpulse.contracts.tasks.task_events import StartCriterion  # noqa: PLC0415

    try:
        TypeAdapter(StartCriterion).validate_python(entry)
    except ValidationError:
        return False
    return True


def block_criteria(description: str) -> tuple[list[dict[str, Any]], list[str]]:
    """The description's legacy block as Start Criteria entries, and the ids of those that are no event wait or the field would refuse."""
    entries: list[dict[str, Any]] = []
    unconverted: list[str] = []
    for raw in _declared(description):
        subject = raw.get("query") or raw.get("expr")
        if raw.get("kind") != CriteriaKind.EVENT or not isinstance(subject, str) or not subject:
            unconverted.append(str(raw["id"]))
            continue
        entry: dict[str, Any] = {"id": str(raw["id"]), "kind": CriteriaKind.EVENT, "subject": subject}
        entry |= {
            key: str(raw[name]) for key, name in (("commit", "commit"), ("expectBy", "expect_by")) if raw.get(name)
        }
        entry |= {"acceptMet": True} if raw.get("accept_met") is True else {}
        if entry["id"] in {each["id"] for each in entries} or not _holds(entry):
            unconverted.append(entry["id"])
            continue
        entries.append(entry)
    return entries, unconverted
