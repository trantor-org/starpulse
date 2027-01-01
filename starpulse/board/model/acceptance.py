"""Which acceptance criteria of a task are still open, neither checked nor struck through (`~~text~~`), what proves each
one."""

import json
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from starpulse.contracts.values.task_values import ProofKind

__all__ = [
    "ADD_CRITERION",
    "appended",
    "counts_merge",
    "evidence_of",
    "open_criteria",
    "open_sign_off",
    "proof_of",
    "proven",
    "resolved",
    "signs_off",
    "struck",
    "worded",
]

#: The key of an edit that names one criterion to add, as `appended` does, to those the task holds as it is written.
ADD_CRITERION = "addCriterion"

_STRIKE = "~~"
_WORD, _EVENT, _SIGN_OFF = ProofKind.WORD, ProofKind.EVENT, ProofKind.SIGN_OFF
#: The fields of a criterion that say what proves it; a word criterion, the default, holds none.
_PROOF_KEYS = ("proof", "machine", "event")


def proof_of(criterion: Mapping[str, Any]) -> dict[str, str]:
    """The proof fields `criterion` holds, none for a word criterion."""
    proof = criterion.get("proof") or _WORD
    if proof == _WORD:
        return {}
    if proof == _EVENT:
        return {"proof": proof, "machine": criterion.get("machine") or "", "event": criterion.get("event") or ""}
    return {"proof": proof}


def worded(criterion: Mapping[str, Any]) -> bool:
    """Whether the agent's word proves `criterion`."""
    return not proof_of(criterion)


def evidence_of(criterion: Mapping[str, Any]) -> dict[str, Any]:
    """The `evidence` field of what met or struck `criterion`, none while nothing did; a stored row holds it as JSON
    text."""
    held = criterion.get("evidence")
    if isinstance(held, str):
        held = json.loads(held) if held.startswith("{") else None
    return {"evidence": held} if held else {}


def proven(held: Iterable[Mapping[str, Any]], written: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """The `written` criteria, each holding its proof: the one it names, else that of the `held` one of its number.

    What met or struck a criterion stays with it while it is resolved and reads and is proven as before; no writer names
    it."""
    before = {item["n"]: item for item in held}
    listed = []
    for item in written:
        old = before.get(item.get("n"), {})
        proof = proof_of(item) if item.get("proof") else proof_of(old)
        same = resolved(item) and item["text"] == old.get("text") and proof == proof_of(old)
        kept = {key: value for key, value in item.items() if key not in (*_PROOF_KEYS, "evidence")}
        listed.append(kept | proof | (evidence_of(old) if same else {}))
    return listed


def signs_off(criterion: Mapping[str, Any]) -> bool:
    """Whether the operator's sign-off proves `criterion`."""
    return proof_of(criterion).get("proof") == _SIGN_OFF


def open_sign_off(held: Iterable[Mapping[str, Any]], number: int) -> bool:
    """Whether criterion `number` of `held` is a sign-off neither checked nor struck through."""
    return any(item["n"] == number and signs_off(item) and not resolved(item) for item in held)


def _strike_note(text: str) -> str | None:
    """The note after the struck span `text` opens with, None for a text that opens with none."""
    text = text.strip()
    head, closed, note = text.removeprefix(_STRIKE).partition(_STRIKE)
    if not (text.startswith(_STRIKE) and head.strip() and closed and _STRIKE not in note):
        return None
    return note.strip()


def struck(criterion: Mapping[str, Any]) -> bool:
    """Whether the text of `criterion` is struck through."""
    return _strike_note(str(criterion["text"])) is not None


def resolved(criterion: Mapping[str, Any]) -> bool:
    """Whether `criterion` is checked or its text is struck through."""
    return bool(criterion["checked"]) or struck(criterion)


def counts_merge(criterion: Mapping[str, Any]) -> bool:
    """Whether the merge of a task's pull requests meets `criterion`, which is not struck through."""
    return (
        criterion.get("machine") == "pull-request" and criterion.get("event") == "PR_MERGED" and not struck(criterion)
    )


def appended(held: Sequence[Mapping[str, Any]], new: Mapping[str, Any]) -> list[Mapping[str, Any]] | None:
    """`held` with the criterion `new`: None where one of its text and proof is held, struck or not. An open word
    criterion of its text takes its proof; else `new` goes after those held, unchecked."""
    text, proof = new["text"], proof_of(new)
    for item in held:
        written = str(item["text"]).strip()
        if proof_of(item) == proof and (written == text or written.startswith(f"{_STRIKE}{text}{_STRIKE}")):
            return None
    for at, item in enumerate(held):
        if worded(item) and not resolved(item) and str(item["text"]).strip() == text:
            return [*held[:at], {**item, **proof}, *held[at + 1 :]]
    return [*held, {**proof, "text": text, "checked": False}]


def open_criteria(criteria: Iterable[Mapping[str, Any]]) -> list[tuple[int, str]]:
    """Each open criterion as its own number and text, in order."""
    return [(item["n"], str(item["text"])) for item in criteria if not resolved(item)]
