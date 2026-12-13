"""The verb tools of a task's writes: one small tool each to check a criterion, comment, ask the operator, relay their
answer and freeze or lift a freeze.

Each tool's schema holds only its own fields and its call is one `PATCH /api/tasks/{id}` whose body holds only what the
tool writes, so none loads `board_edit`'s schema of every task field. A session holding a task names none: the call is
for the task it holds.
"""

import re
from collections.abc import Callable, Mapping
from typing import Any

from starpulse.cli import agent_wire
from starpulse.cli.lane_api import ApiTool
from starpulse.contracts.operator_ask import OperatorAsk, render

__all__ = ["PATTERN_RULES", "verb_tools"]

_PATH = "/api/tasks/{task}"
_TEXT = {"type": "string", "pattern": r"\S"}
_CRITERIA = "query Criteria($id: ID!) { task(id: $id) { record } }"
_LINE = {"type": "string", "pattern": r"^[^\n]*\S[^\n]*$"}
_OPTION = {"type": "string", "pattern": r"^[^;\n]*[^;\s][^;\n]*$"}
_QUESTION = {"type": "string", "pattern": r"^[^\n]*\?$"}
#: What a refusal says an argument missing each pattern must do.
PATTERN_RULES = {
    _TEXT["pattern"]: "must not be blank",
    _LINE["pattern"]: "must be one non-blank line",
    _OPTION["pattern"]: "must be one non-blank line without `;`",
    _QUESTION["pattern"]: "must be one line ending in `?`",
}
_CHOICE = re.compile(r"\A\W*(archive|redeliver|wait)\b", re.IGNORECASE)


def _check(arguments: Mapping[str, Any], base: str) -> dict[str, Any]:
    """The edit of the criteria list over the list as the board holds it now, the evidence its comment."""
    task, n = arguments["task"], arguments["n"]
    found = agent_wire.graphql(base, _CRITERIA, {"id": task})["task"]
    held = (found or {}).get("record", {}).get("acceptanceCriteria") or []
    if not 1 <= n <= len(held):
        raise agent_wire.CliError("not_found", f"{task} has no acceptance criterion {n}: it has {len(held)}")
    checked = arguments.get("checked", True)
    changed = [{**item, "checked": checked} if place == n else item for place, item in enumerate(held, 1)]
    return {
        "base": {"acceptanceCriteria": held},
        "changes": {"acceptanceCriteria": changed},
        "comment": arguments["evidence"],
    }


def _ask(arguments: Mapping[str, Any], base: str) -> dict[str, Any]:
    """The ask as the paragraph the board parses back into its four stored fields."""
    ask: OperatorAsk = {
        "happened": arguments["happened"],
        "blocker": arguments["blocker"],
        "options": arguments["options"],
        "question": arguments["question"],
    }
    return {"changes": {"needsAttention": render(ask)}}


def _answer(arguments: Mapping[str, Any], base: str) -> dict[str, Any]:
    words = " ".join(arguments["words"].split())
    citation = arguments["citation"]
    choice = arguments.get("choice") or (named[1].lower() if (named := _CHOICE.match(words)) else "other")
    return {
        "changes": {"answer": {"citation": citation, "words": words, "choice": choice}},
        "comment": f"Operator answer ({citation}): {words}",
    }


def _freeze(arguments: Mapping[str, Any], base: str) -> dict[str, Any]:
    return {"changes": {"frozen": None if arguments.get("lift") else {"reason": arguments["reason"]}}}


def _verb(
    name: str,
    description: str,
    properties: dict[str, Any],
    required: list[str],
    body: Callable[[Mapping[str, Any], str], dict[str, Any]],
    *,
    held: bool,
    extra: dict[str, Any] | None = None,
) -> ApiTool:
    """`name` as a tool over `PATCH /api/tasks/{task}`: a session on no task names the `task`, one holding a task is
    served the tool for it."""
    task = {**_TEXT, "description": "the task's key (`PROJ-45`)"}
    schema = {
        "type": "object",
        "properties": {"task": task, **properties},
        "required": [*([] if held else ["task"]), *required],
        "additionalProperties": False,
        **(extra or {}),
    }
    return ApiTool(name, "PATCH", _PATH, description, schema, {"task": "path"}, body=body)


def verb_tools(held: bool) -> list[ApiTool]:
    """The verb tools, for a session that holds a task (`held`) or none."""
    return [
        _verb(
            "board_comment",
            "Add a comment to the task.",
            {"text": {**_TEXT, "description": "the comment"}},
            ["text"],
            lambda arguments, base: {"comment": arguments["text"]},
            held=held,
        ),
        _verb(
            "board_check",
            "Check or uncheck one acceptance criterion in one write, recording the evidence (the command run and its "
            "result) as the task's comment.",
            {
                "n": {"type": "integer", "minimum": 1, "description": "the criterion's number"},
                "evidence": {**_TEXT, "description": "the command run and its result"},
                "checked": {"type": "boolean", "description": "false to uncheck (default: true)"},
            },
            ["n", "evidence"],
            _check,
            held=held,
        ),
        _verb(
            "board_ask",
            "Park the task for the operator with one question only they can answer; the board stores it as the task's "
            "ask and the task actor moves the task to Needs attention.",
            {
                "happened": {**_LINE, "description": "what happened, on one line"},
                "blocker": {**_LINE, "description": "what stops the work"},
                "options": {
                    "type": "array",
                    "minItems": 2,
                    "maxItems": 5,
                    "items": _OPTION,
                    "description": "the operator's choices, the recommendation first; none holds `;`",
                },
                "question": {**_QUESTION, "description": "the question, ending in `?`"},
            },
            ["happened", "blocker", "options", "question"],
            _ask,
            held=held,
        ),
        _verb(
            "board_answer",
            "Record the operator's answer to the ask the task stores, and the comment that quotes it.",
            {
                "citation": {
                    **_TEXT,
                    "description": "where the operator wrote the words: a message id or turn, on one line with no parentheses",
                },
                "words": {**_TEXT, "description": "the operator's own words, on one line; never an agent's"},
                "choice": {
                    "enum": ["archive", "redeliver", "wait", "other"],
                    "description": "the action the words name (default: the words' first word, else other)",
                },
            },
            ["citation", "words"],
            _answer,
            held=held,
        ),
        _verb(
            "board_freeze",
            "Freeze the task in its lane with the reason, or lift its freeze.",
            {
                "reason": {**_TEXT, "description": "why the task is frozen"},
                "lift": {"const": True, "description": "lift the freeze, naming no reason"},
            },
            [],
            _freeze,
            held=held,
            extra={"oneOf": [{"required": ["reason"]}, {"required": ["lift"]}]},
        ),
    ]
