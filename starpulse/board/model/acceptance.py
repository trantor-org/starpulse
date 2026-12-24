"""Which acceptance criteria of a task are still open, neither checked nor struck through (`~~text~~`), what proves each
one, and what a writer may not meet."""

from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from starpulse.contracts.store_values import Deed

__all__ = [
    "ADD_CRITERION",
    "RENDER_APPROVAL",
    "appended",
    "open_criteria",
    "proof_of",
    "proven",
    "resolved",
    "unmet_by",
    "worded",
]

#: The key of an edit that names one criterion to add, as `appended` does, to those the task holds as it is written.
ADD_CRITERION = "addCriterion"

#: The opening of the criterion a UI task carries for the operator's render approval: it lifts a `standard` default
#: model to `deep` at effort `high`, and the merge checks it.
RENDER_APPROVAL = "Operator approved the render:"
_STRIKE = "~~"
_WORD, _EVENT, _SIGN_OFF = "word", "event", "sign-off"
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


def proven(held: Iterable[Mapping[str, Any]], written: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """The `written` criteria, each holding its proof: the one it names, else that of the `held` one of its number."""
    kept = {item["n"]: proof_of(item) for item in held}
    return [
        {key: value for key, value in item.items() if key not in _PROOF_KEYS}
        | (proof_of(item) if item.get("proof") else kept.get(item.get("n"), {}))
        for item in written
    ]


def _strike_note(text: str) -> str | None:
    """The note after the struck span `text` opens with, None for a text that opens with none."""
    text = text.strip()
    head, closed, note = text.removeprefix(_STRIKE).partition(_STRIKE)
    if not (text.startswith(_STRIKE) and head.strip() and closed and _STRIKE not in note):
        return None
    return note.strip()


def resolved(criterion: Mapping[str, Any]) -> bool:
    """Whether `criterion` is checked or its text is struck through."""
    return bool(criterion["checked"]) or _strike_note(str(criterion["text"])) is not None


def appended(held: Sequence[Mapping[str, Any]], new: Mapping[str, Any]) -> list[Mapping[str, Any]] | None:
    """`held` with the criterion `new` after it, unchecked; None where one of its text and proof is held, struck or
    not."""
    text, proof = new["text"], proof_of(new)
    for item in held:
        written = str(item["text"]).strip()
        if proof_of(item) == proof and (written == text or written.startswith(f"{_STRIKE}{text}{_STRIKE}")):
            return None
    return [*held, {**proof, "text": text, "checked": False}]


def open_criteria(criteria: Iterable[Mapping[str, Any]]) -> list[tuple[int, str]]:
    """Each open criterion as its own number and text, in order."""
    return [(item["n"], str(item["text"])) for item in criteria if not resolved(item)]


def unmet_by(
    held: Sequence[Mapping[str, Any]], written: Sequence[Mapping[str, Any]], *, operator: bool
) -> tuple[Deed, int | None, str] | None:
    """Why the write of the `written` criteria over the `held` ones meets one its writer may not, as the deed (`check`,
    `strike`, `removal` or `no_reason`), the criterion's number (None for a new one) and its proof. Only the `operator`
    checks a criterion the agent's word does not prove, or strikes or removes a sign-off; no one strikes with no reason."""
    before = {item["n"]: item for item in held}
    after = proven(held, written)
    numbered = {item["n"]: item for item in after if "n" in item}
    if not operator:
        for n, item in before.items():
            if proof_of(item).get("proof") != _SIGN_OFF:
                continue
            now = numbered.get(n)
            if now is None or proof_of(now) != proof_of(item):
                return "removal", n, _SIGN_OFF
            if _strike_note(now["text"]) is not None and _strike_note(item["text"]) is None:
                return "strike", n, _SIGN_OFF
    for item in after:
        old = before.get(item.get("n"))
        # the held proof first: a write that turns a criterion into a word one does not check it
        proof = proof_of(old or {}).get("proof") or proof_of(item).get("proof") or _WORD
        was_checked = bool(old and old["checked"])
        # checked before stays checked only under the proof it was met by, or as a word criterion
        kept = was_checked and (worded(item) or proof_of(old) == proof_of(item))
        if not operator and proof != _WORD and item["checked"] and not kept:
            return "check", item.get("n"), proof
        if _strike_note(item["text"]) == "" and (old is None or old["text"] != item["text"]):
            return "no_reason", item.get("n"), proof
    return None
