"""A declared board policy judged as the write path judges it, for a test of a project's own rule documents.

`bindings` is the `bindings` list of a `board-rules` policy document. A rule is judged on the `front` matter a write
leaves, its Markdown `body` and what it was before; a test names only the facts a rule reads.
"""

import re
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import ExitStack
from typing import Any
from unittest import mock

from starpulse.board.adapters import native_record, native_writes
from starpulse.board.model import cells
from starpulse.board.model.acceptance import struck
from starpulse.board.model.bindings import Policy, guards_of, policy_of
from starpulse.board.model.judge import Judge, compiled, compiled_guards
from starpulse.board.model.markdown import attention_ask
from starpulse.contracts.pulls.pull_urls import pull_at
from starpulse.contracts.tasks.operator_ask import render
from starpulse.contracts.values.pull_values import TaskLinkRole
from starpulse.contracts.values.state_values import Lane
from starpulse.runtime.collaborators.forge_changes import FORGE_CHANGES

__all__ = [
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


def _broken(
    declared: Sequence[Mapping[str, Any]],
    earlier: tuple[Mapping[str, Any], str] | None,
    front: Mapping[str, Any],
    body: str,
    actor: str,
    **reads: Any,
) -> Iterator[str]:
    """The reason of each of the `declared` guards the write breaks, each judged alone by the Board crate."""
    compiled_guards(declared)  # a guard the board cannot read is named by its place in the whole list
    for guard in declared:
        held = compiled_guards([guard])
        if Judge(rules=lambda held=held: held, **reads).verdict(earlier, front, body, actor, audit=True).rule:
            yield str(guard["reason"]).strip()


def policy(bindings: Sequence[Mapping[str, Any]]) -> Policy:
    """The policy `bindings` declare: its `rules`, each with its `position`, `condition`, `reason`, `skill` and `unless_actor`."""
    return policy_of(bindings)


def guards(bindings: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """The board guards `bindings` declare, each as `{on, condition, reason, ...}`."""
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
    earlier = None if before is None else (before, "")
    return next(_broken(declared, earlier, after, "", actor, linked=linked, pull_of=pull_of), None)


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
    matrix = _matrix(board or {})
    held = filled(board, front) if board else front
    return next(_broken(declared, None, held, body, "agent", matrix=matrix), None)


def filled(board: Mapping[str, Any], front: Mapping[str, Any]) -> Mapping[str, Any]:
    """`front` of a task created, with the fields the `[board]` table's entry effects of its lane fill."""
    effects = cells.load(board["entry"]) if "entry" in board else ()
    return Judge(effects=effects, matrix=_matrix(board)).entered(front, None)


def _matrix(board: Mapping[str, Any]) -> cells.Matrix:
    return cells.Matrix(board.get("default_profiles", {}), board.get("render_approval", ""))


def _within(body: str, marker: str) -> str:
    found = re.search(rf"<!-- {marker}:BEGIN -->(.*?)<!-- {marker}:END -->", body, re.DOTALL)
    return found.group(1) if found else ""


def _typed_from(body: str) -> dict[str, Any]:
    """The typed keys the write path derives from a task's rendered text, read from a test's hand-written body."""
    items = re.findall(r"^- \[([ xX])\] #\d+ (.*)$", _within(body, "AC"), re.MULTILINE)
    unchecked = [text for box, text in items if box == " " and not struck({"text": text})]
    ask = re.search(r"^## Needs attention\s*\n(.*?)(?=^## |\Z)", body, re.MULTILINE | re.DOTALL)
    return {
        Lane.NEEDS_ATTENTION: ask.group(1).strip() if ask else "",
        "plan": _within(body, "SECTION:PLAN").strip(),
        "notes": _within(body, "SECTION:NOTES").strip(),
        "acceptance_criteria": [text for _box, text in items],
        "checked_criteria": [text for box, text in items if box != " "],
        "unchecked_criteria": unchecked,
        "unchecked_word_criteria": unchecked,  # a checklist line names no proof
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
    cited = (
        delivers
        if delivers is not None
        else [(at.repo, at.number) for ref in after.get("references", []) if (at := pull_at(FORGE_CHANGES, ref))]
    )
    edges = graph or {}
    return list(
        _broken(
            guards_of(policy_of(bindings)),
            None if before is None else ({**before, **_typed_from(earlier_body)}, earlier_body),
            {**after, **_typed_from(body)},
            body,
            actor,
            holders=holders,
            pull_of=lambda _repo, _number: pull,
            trail_of=lambda _machine, _task: trail,
            linked=lambda _uuid: [(TaskLinkRole.DELIVERS, repo, int(number)) for repo, number in cited],
            dependencies_of=lambda ids: {i: edges[i] for i in ids if i in edges},
            matrix=matrix or {},
            state_of=(states or {}).get,
        )
    )


def standing(
    bindings: Sequence[Mapping[str, Any]], front: Mapping[str, Any], body: str, lane: str
) -> dict[str, Any] | None:
    """The move update of the declared rule that refuses moving a task with `front` and `body` to `lane`, or None."""
    held = compiled(policy_of(bindings))
    return Judge(rules=lambda: held).standing(front, body, lane)


def standing_without_markdown(
    bindings: Sequence[Mapping[str, Any]], front: Mapping[str, Any], lanes: Sequence[str]
) -> None:
    """Judge a move of a task with `front` to each of `lanes`, failing if any rule renders the task's Markdown to do it."""

    def raises(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("a stored rule's move rendered Markdown")

    held = compiled(policy_of(bindings))
    judge = Judge(rules=lambda: held)
    with ExitStack() as stack:
        stack.enter_context(mock.patch.object(native_writes, "_file_of", raises))  # its caller
        for name in ("_set_text", "_marked", "_appended_comments"):
            stack.enter_context(mock.patch.object(native_record, name, raises))
        for lane in lanes:
            judge.standing(front, "", lane)
