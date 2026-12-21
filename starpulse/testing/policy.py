"""A declared board policy judged as the write path judges it, for a test of a project's own rule documents.

`bindings` is the `bindings` list of a `board-rules` policy document. A rule is judged on the `front` matter a write
leaves, its Markdown `body` and what it was before; a test names only the facts a rule reads.
"""

import dataclasses
import re
from collections.abc import Callable, Mapping, Sequence
from contextlib import ExitStack
from typing import Any, cast
from unittest import mock

from starpulse.board.adapters import native_record, native_writes
from starpulse.board.model import entry, rules
from starpulse.board.model.bindings import Policy, guards_of, policy_of
from starpulse.board.model.guard import Guard
from starpulse.board.model.markdown import attention_ask
from starpulse.contracts.operator_ask import SPENT_NUDGE, SPENT_RESUME, render
from starpulse.contracts.pull_urls import pull_at
from starpulse.runtime.forge_changes import FORGE_CHANGES

__all__ = [
    "SPENT_NUDGE",
    "SPENT_RESUME",
    "Policy",
    "ask_text",
    "broken",
    "created_refusal",
    "filled",
    "guards",
    "policy",
    "refusal",
    "standing",
    "standing_without_markdown",
]

_NO_HOLDERS: Callable[[str, str], list[str]] = lambda _field, _value: []  # noqa: E731


def policy(bindings: Sequence[Mapping[str, Any]]) -> Policy:
    """The policy `bindings` declare: its `rules`, each with its `position`, `require`, `reason`, `skill` and `unless_actor`."""
    return policy_of(bindings)


def guards(bindings: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """The board guards `bindings` declare, each as `{on, require, reason, ...}`."""
    return guards_of(policy_of(bindings))


def ask_text(happened: str, blocker: str, options: Sequence[str], question: str) -> str:
    """The Needs attention text of an ask with these parts, as the board stores it."""
    return render(attention_ask(happened, blocker, tuple(options), question))


def refusal(
    declared: Sequence[Mapping[str, Any]],
    before: Mapping[str, Any] | None,
    after: Mapping[str, Any],
    actor: str,
    *,
    linked: Callable[[str], Sequence[tuple[str, str, int]]] = lambda _uuid: (),
    pull_of: Callable[[str, int], Mapping[str, Any] | None] = lambda _repo, _number: None,
) -> str | None:
    """The reason of the first of the `declared` guards the write by `actor` from `before` (None: a create) to `after` breaks, or None.

    `linked` gives the pull requests a task of a UUID links to, and `pull_of` the verdict record of the pull request of a repository and number.
    """
    earlier = rules.Record(before) if before is not None else None
    held = rules.Record(after, linked=linked, pull_of=pull_of, changes=FORGE_CHANGES)
    refused = rules.evaluate(rules.load(list(declared)), earlier, held, actor).refused
    return refused.reason if refused else None


def created_refusal(
    declared: Sequence[Mapping[str, Any]],
    front: Mapping[str, Any],
    body: str = "",
    *,
    board: Mapping[str, Any] | None = None,
) -> str | None:
    """The reason the `declared` guards refuse creating a task with `front` and `body` as an agent, or None.

    `board` is the `[board]` table of the config: with it the lane's entry effects fill `front` first, as a create does,
    and the matrix cells are in reach of the rules.
    """
    matrix = dict(board.get("default_profiles", {})) if board else {}
    verdict = rules.evaluate(
        rules.load(list(declared)),
        None,
        rules.Record(filled(board, front) if board else front, body, matrix=matrix, changes=FORGE_CHANGES),
        "agent",
    )
    return verdict.refused.reason if verdict.refused else None


def filled(board: Mapping[str, Any], front: Mapping[str, Any]) -> Mapping[str, Any]:
    """`front` of a task created, with the fields the `[board]` table's entry effects of its lane fill."""
    effects = entry.load(board["entry"], board.get("default_profiles", {})) if "entry" in board else ()
    return entry.entered(effects, front, None)


def _within(body: str, marker: str) -> str:
    found = re.search(rf"<!-- {marker}:BEGIN -->(.*?)<!-- {marker}:END -->", body, re.DOTALL)
    return found.group(1) if found else ""


def _typed_from(body: str) -> dict[str, Any]:
    """The typed keys the write path derives from a task's rendered text, read from a test's hand-written body."""
    items = re.findall(r"^- \[([ xX])\] #\d+ (.*)$", _within(body, "AC"), re.MULTILINE)
    ask = re.search(r"^## Needs attention\s*\n(.*?)(?=^## |\Z)", body, re.MULTILINE | re.DOTALL)
    return {
        "needs_attention": ask.group(1).strip() if ask else "",
        "plan": _within(body, "SECTION:PLAN").strip(),
        "notes": _within(body, "SECTION:NOTES").strip(),
        "acceptance_criteria": [text for _box, text in items],
        "checked_criteria": [text for box, text in items if box != " "],
        "unchecked_criteria": [text for box, text in items if box == " "],
        "comments": re.findall(
            r"^author:[^\n]*\n---\n(.*?)\n---$", _within(body, "COMMENTS"), re.MULTILINE | re.DOTALL
        ),
    }


def broken(
    bindings: Sequence[Mapping[str, Any]],
    before: Mapping[str, Any] | None,
    after: Mapping[str, Any],
    body: str = "",
    *,
    actor: str = "agent",
    earlier_body: str = "",
    holders: Callable[[str, str], list[str]] = _NO_HOLDERS,
    graph: Mapping[str, Sequence[str]] | None = None,
    matrix: Mapping[str, Mapping[str, str]] | None = None,
    pull: Mapping[str, Any] | None = None,
    trail: Sequence[Mapping[str, Any]] = (),
    states: Mapping[str, str] | None = None,
    delivers: Sequence[tuple[str, str]] | None = None,
) -> list[str]:
    """The reasons of the declared rules the write by `actor` from `before` (None: a create) to `after` breaks.

    The typed keys the write path derives (criteria, comments, the ask, the plan and notes) are read from `body` and
    `earlier_body`. `holders` answers the open tasks whose field holds a value, `graph` each task's dependencies,
    `states` another task's state, `pull` the verdict record of the pull request every `delivers` link reaches, `trail` the
    steps of the task's row on any machine, and `delivers` the
    `(repository, number)` links of the task (the pull request URLs in its `references` when none).
    """
    declared = rules.load(guards_of(policy_of(bindings)))
    after = {**after, **_typed_from(body)}
    earlier = (
        rules.Record({**before, **_typed_from(earlier_body)}, earlier_body, holders=holders)
        if before is not None
        else None
    )
    cited = (
        delivers
        if delivers is not None
        else [(at.repo, at.number) for ref in after.get("references", []) if (at := pull_at(FORGE_CHANGES, ref))]
    )
    held = dataclasses.replace(
        rules.Record(
            after,
            body,
            holders=holders,
            pull_of=lambda _repo, _number: pull,
            trail_of=lambda _machine, _task: trail,
            linked=lambda _uuid: [("delivers", repo, int(number)) for repo, number in cited],
            changes=FORGE_CHANGES,
        ),
        earlier=earlier,
    )
    edges = graph or {}
    record = dataclasses.replace(
        held,
        dependencies_of=lambda ids: {i: edges[i] for i in ids if i in edges},
        matrix=matrix or {},
        state_of=(states or {}).get,
    )
    return [r.reason for r in declared if r.judges(earlier, record, actor) and not r.require(record)]


def standing(
    bindings: Sequence[Mapping[str, Any]], front: Mapping[str, Any], body: str, lane: str
) -> dict[str, Any] | None:
    """The move update of the declared rule that refuses moving a task with `front` and `body` to `lane`, or None."""
    return Guard(rules=rules.load(guards_of(policy_of(bindings)))).standing(front, body, lane)


def standing_without_markdown(
    bindings: Sequence[Mapping[str, Any]], front: Mapping[str, Any], lanes: Sequence[str]
) -> None:
    """Judge a move of a task with `front` to each of `lanes`, failing if any rule renders the task's Markdown to do it."""

    def raises(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("a stored rule's move rendered Markdown")

    guard = Guard(rules=rules.load(guards_of(policy_of(bindings))))
    with ExitStack() as stack:
        stack.enter_context(mock.patch.object(native_writes, "_file_of", raises))  # its caller
        for name in ("_set_text", "_marked", "_appended_comments"):
            stack.enter_context(mock.patch.object(native_record, name, raises))
        for lane in lanes:
            guard.standing(front, cast(Any, None), lane)  # a body read would fail on None
