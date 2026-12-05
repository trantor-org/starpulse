"""The OpenAPI 3.1 document of every route the registry names, as `openapi.json` holds it."""

import json
import re
import typing
from functools import cache
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from starpulse.contracts.api.declared import REF, TAGS, Op, bounded, components, models_of, parameters, tag
from starpulse.contracts.api.dto.errors import REFUSED, ApiError
from starpulse.contracts.api.registry import ROUTES
from starpulse.contracts.api.schema import _Generator

#: Where the document is written, beside `api.schema.json`.
OPENAPI = Path(__file__).parents[2] / "schemas" / "openapi.json"


def schema_of(model: type[BaseModel], mode: typing.Literal["validation", "serialization"]) -> dict[str, Any]:
    """`model`'s JSON schema as its component holds it: nested models are referenced, not inlined."""
    found = model.model_json_schema(by_alias=True, ref_template=REF, schema_generator=_Generator, mode=mode)
    found.pop("$defs", None)
    return bounded(found)


def _ref(models: list[type[BaseModel]]) -> dict[str, Any]:
    # `anyOf`: answers such as `Restored` and `Retired` share a shape, so `oneOf` would match several branches
    refs = [{"$ref": REF.format(model=model.__name__)} for model in models]
    return refs[0] if len(refs) == 1 else {"anyOf": refs}


def _answers(op: Op, refuses: bool) -> dict[str, Any]:
    models = models_of(op.body)
    failed = [m for m in models if issubclass(m, ApiError)]
    passed = [m for m in models if m not in failed]
    schema = _ref(passed) if passed else {"type": "object"}
    answers: dict[str, Any] = {
        status: {"description": "The answer", "content": {"application/json": {"schema": schema}}}
        for status in op.status
    }
    for status, media, description, *model in op.extra:
        answer = answers.setdefault(status, {"description": description, "content": {}})
        answer["content"][media] = {
            "schema": _ref(model) if model else {"type": "string"} if media == "text/event-stream" else schema
        }
    if refuses:  # one model of each status, so no schema stands under two
        for status, bodies in REFUSED.items():
            answers.setdefault(str(status), {"description": "A refusal", "content": {}})["content"].setdefault(
                "application/json",
                {"schema": _ref(list(bodies))},  # a body the route declares of itself stands
            )
    elif failed:  # each refusal extends `ApiError`, so a rich body also matches it: `anyOf`, never `oneOf`
        answers["4XX"] = {"description": "A refusal", "content": {"application/json": {"schema": _ref(failed)}}}
    return answers


def _operation(method: str, path: str, op: Op) -> dict[str, Any]:
    listed = parameters(path, op)
    operation: dict[str, Any] = {
        "summary": op.summary,
        "tags": [tag(path)],
        "operationId": f"{method.lower()}_{re.sub(r'\W+', '_', path).strip('_')}",
    }
    if op.description:
        operation["description"] = op.description
    if listed:
        operation["parameters"] = listed
    if isinstance(op.request, str):
        operation["requestBody"] = {"required": True, "content": {op.request: {"schema": {"type": "object"}}}}
    elif op.request is not None:
        body = {"application/json": {"schema": _ref([op.request])}}
        operation["requestBody"] = {"required": method != "DELETE", "content": body}  # an archive's body is optional
    return {**operation, "responses": _answers(op, method != "GET")}


@cache
def _document() -> dict[str, Any]:
    paths: dict[str, Any] = {}
    for (method, path), op in ROUTES.items():
        paths.setdefault(path, {})[method.lower()] = _operation(method, path, op)
    return {
        "openapi": "3.1.0",
        "info": {"title": "StarPulse API", "version": "1", "description": "Every route `starpulse serve` answers."},
        "servers": [{"url": "/"}],
        "tags": [{"name": name, "description": text} for name, text in TAGS.items()],
        "paths": paths,
        "components": {"schemas": components((method, op) for (method, _), op in ROUTES.items())},
    }


def document() -> dict[str, Any]:
    """The document: a copy, so a caller may change it."""
    return json.loads(render())


def render() -> str:
    return json.dumps(_document(), indent=2) + "\n"
