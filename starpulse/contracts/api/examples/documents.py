"""What the OpenAPI document says of the documents paths beyond what their models declare: the words of each operation
and parameter, the retry key header and the examples.

A task's and a milestone's documents are served alike, so one description serves both, naming the parent in each.
"""

import re
from typing import Any

__all__ = ["describe"]

_PATH = re.compile(r"^/api/v1/(task|milestone)s/\{\w+Id\}/documents(?P<item>/\{documentId\})?(?::(?P<verb>\w+))?$")
_TASK = "0199a1c2-7d3e-7b4a-9c1f-2a6b5d8e4f10"
#: The parent and the document an example path names, by whether the path reads or edits one document.
_NAMED = {
    True: {"taskId": _TASK, "milestoneId": "01999c51-4a20-7f19-b6d8-0e3c7a9b1d25"},
    False: {"taskId": _TASK, "milestoneId": "8c93cf58-b37b-5d1d-bd80-0da330e9966e"},
}
_DOCUMENT = {True: "01999d77-9c04-7e63-a15b-48f2c6d0e839", False: "b445f9a1-4c8b-5a4b-a057-7216d387bebd"}
_PAGE = "# Orders list paging\n\nThe list answers at most 50 orders a page."
_NOTES = "# Orders list paging notes\n\nCheck the cursor handling."
_ETAG = "c6cbc5b40224adcd"

_RETRY = {
    "name": "Idempotency-Key",
    "in": "header",
    "required": False,
    "schema": {"type": "string", "minLength": 1, "maxLength": 128},
    "description": "Optional client retry key for this write, 1 to 128 characters; resending the same key returns the "
    "first answer without writing again.",
}
_VIEW = "The representation returned: BASIC is the summary representation; FULL is the detailed representation."
_PAGE_TOKEN = "The nextPageToken of the previous page, sent with the same filter; omitted for the first page."
_NAMING = (
    "The API spells out document and documents. Other fields use abbreviations such as config, id, info, spec and "
    "stats, and SPEC keeps the name spec."
)
_LIST = {
    "task": "A page of the documents whose parent is this task. It does not include the documents of the task's "
    "milestone; read those with GET /api/v1/milestones/{milestoneId}/documents using the task's milestoneId.\n\n"
    + _NAMING,
    "milestone": "A page of the documents whose parent is this milestone. It does not include the documents of the "
    "milestone's tasks. A task under a milestone reads the milestone's SPEC here with filter type=\"SPEC\".\n\n"
    + _NAMING,
}
_GET = "Returns the document, including its one parent, by the document's UUID."
_PATCH = "Updates the document. The parent task or milestone cannot be changed."
#: By verb: the operation's words and its answer's.
_ACTIONS = {
    "archive": (
        "Archive a document. Keeps the current archive behavior and checks; answers 200 with the archived resource.",
        "The archived resource, in the requested view",
    ),
    "unarchive": (
        "Restore an archived document; answers 200 with the restored resource in the requested view.",
        "The restored resource, in the requested view",
    ),
}
_SECOND_SPEC = {
    "summary": "A second SPEC on one milestone",
    "value": {
        "error": {
            "code": 409,
            "status": "ALREADY_EXISTS",
            "message": "The milestone already has a SPEC; edit it instead.",
            "details": [
                {"reason": "DOCUMENT_SPEC_EXISTS", "metadata": {"milestoneId": _NAMED[True]["milestoneId"]}},
            ],
        }
    },
}
_ON_TASK = {
    "summary": "A SPEC or POSTMORTEM created under a task",
    "value": {
        "error": {
            "code": 400,
            "status": "INVALID_ARGUMENT",
            "message": "A SPEC or POSTMORTEM belongs only to a milestone, not to a task.",
            "details": [
                {"reason": "DOCUMENT_TASK_LINK_REFUSED", "metadata": {"type": "POSTMORTEM", "taskId": _TASK}},
            ],
        }
    },
}
_CREATE_REFUSALS = {
    "task": {"specOrPostmortemOnTask": _ON_TASK},
    "milestone": {"milestoneAlreadyHasSpec": _SECOND_SPEC},
}


def describe(document: dict[str, Any]) -> None:
    """Write what `document` says of the documents paths."""
    for path, item in document["paths"].items():
        if found := _PATH.match(path):
            noun, one, verb = found[1], bool(found["item"]), found["verb"]
            for method, operation in item.items():
                _operation(document, path, noun, method, one, verb, operation)
    document["components"].setdefault("parameters", {})["IdempotencyKey"] = _RETRY


def _operation(
    document: dict[str, Any],
    path: str,
    noun: str,
    method: str,
    one: bool,
    verb: str | None,
    operation: dict[str, Any],
) -> None:
    parameters = operation["parameters"]
    for parameter in parameters:
        _parameter(noun, one and not verb, parameter)
    if method != "get":
        parameters.append({"$ref": "#/components/parameters/IdempotencyKey"})
    responses = operation["responses"]
    if verb:
        operation["description"], responses["200"]["description"] = _ACTIONS[verb]
        content = responses["200"]["content"]["application/json"]
        content["schema"].pop("title", None)
        left = {"archivedOn": "2026-01-15T18:12:00Z"} if verb == "archive" else {}
        content["examples"] = {
            "FULL": {"value": _read(noun, _PAGE) | left},
            "BASIC": {"value": _read(noun) | left},
        }
    elif method == "patch":
        operation["description"] = _PATCH
        operation["requestBody"]["content"]["application/json"]["example"] = {
            "fields": {"title": "Orders list paging"},
            "etag": _ETAG,
        }
        responses["200"]["content"]["application/json"]["example"] = _read(noun)
    elif one:
        operation["description"] = _GET
        content = responses["200"]["content"]["application/json"]
        content["schema"]["title"] = "Response Get Api V1 Documents Id"
        content["examples"] = {"FULL": {"value": _read(noun, _PAGE)}, "BASIC": {"value": _read(noun)}}
    elif method == "get":
        operation["description"] = _LIST[noun]
        responses["200"]["content"]["application/json"]["examples"] = {
            view: {"value": {"nextPageToken": "", "totalSize": 1, "documents": [_filed(noun, body)]}}
            for view, body in (("BASIC", None), ("FULL", _NOTES if noun == "task" else _PAGE))
        }
    else:
        words = document["components"]["schemas"]["DocumentCreateRequestV1"]["description"]
        operation["description"] = f"POST {path}: {words}"
        created = _filed(noun)
        operation["requestBody"]["content"]["application/json"]["example"] = {
            "title": created["title"],
            "type": created["type"],
            "body": _NOTES if noun == "task" else _PAGE,
        }
        responses["201"]["content"]["application/json"]["example"] = created
        refused = responses["4XX"]["content"]["application/json"]
        refused.pop("example", None)
        refused["examples"] = _CREATE_REFUSALS[noun]


def _parameter(noun: str, read: bool, parameter: dict[str, Any]) -> None:
    name = parameter["name"]
    if parameter["in"] == "path":
        owner = "document" if name == "documentId" else noun
        parameter["schema"] = {"type": "string", "format": "uuid"}
        parameter["description"] = (
            f"The UUID of the {owner}. Its key, or a key it had before, is accepted too, as a temporary lookup."
        )
        parameter["example"] = _DOCUMENT[read] if name == "documentId" else _NAMED[read][name]
    elif name == "view":
        parameter["description"] = f"{_VIEW} Default: {parameter['schema']['default']}."
    elif name == "pageToken":
        parameter["description"] = _PAGE_TOKEN
    elif name == "filter":
        parameter["description"] = _filter(noun)
        parameter["examples"] = _filter_examples(noun)


def _filter(noun: str) -> str:
    return (
        f"Filter choosing among the {noun}'s documents.\n\n| Field | Use | Keeps |\n|---|---|---|\n"
        "| id | `=` `!=` | with this UUID |\n"
        "| type | `=` `!=` | of this type: `SPEC`, `POSTMORTEM`, `REFERENCE`, `OTHER` |\n"
        "| archived | `=` `!=` | archived or not |\n\n`archived` takes true or false.\n\n"
        "Archived records are left out unless the filter names `archived`, or only `id=`.\n\n"
        "Join comparisons with AND or OR; OR binds tighter, and there are no parentheses. Quote a value that holds a "
        'space, such as "two words".'
    )


def _filter_examples(noun: str) -> dict[str, Any]:
    path = f"/api/v1/{noun}s/{_NAMED[True][f'{noun}Id']}/documents"
    asked = [
        ("byType", "Working documents", 'type="OTHER"'),
        ("archived", "Archived documents", 'type="REFERENCE" AND archived=true OR archived=false'),
    ]
    if noun == "milestone":
        asked.append(("spec", "The milestone's SPEC", 'type="SPEC"'))
    return {
        name: {
            "summary": summary,
            "value": text,
            "description": f"Full request example: `GET {path}?filter={text}`. URL-encode the filter value when "
            "sending it.",
        }
        for name, summary, text in asked
    }


def _record(noun: str, title: str, path: str, kind: str, body: str | None) -> dict[str, Any]:
    return {
        "id": _DOCUMENT[True],
        "key": "document-7",
        "aliases": ["document-2"],
        "title": title,
        "type": kind,
        "path": path,
        **({} if body is None else {"body": body}),
        "target": None,
        f"{noun}Id": _NAMED[True][f"{noun}Id"],
        "createdOn": "2026-01-15T16:04:00Z",
        "updatedOn": "2026-01-15T18:12:00Z",
        "createdBy": "operator",
        "updatedBy": "operator",
        "etag": _ETAG,
    }


def _read(noun: str, body: str | None = None) -> dict[str, Any]:
    """The document a read or an edit of one answers."""
    kind = "OTHER" if noun == "task" else "SPEC"
    return _record(noun, "Orders list paging", "specifications/orders-list-paging.md", kind, body)


def _filed(noun: str, body: str | None = None) -> dict[str, Any]:
    """The document a create and a list answer: a task's working notes, else the milestone's SPEC."""
    if noun == "milestone":
        return _read(noun, body)
    return _record(noun, "Orders list paging notes", "notes/orders-list-paging-notes.md", "OTHER", body)
