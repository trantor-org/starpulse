"""Which acceptance criteria of a task are still open, neither checked nor struck through (`~~text~~`), what proves each
one, and what a writer may not meet."""

import json
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from starpulse.contracts.values.store_values import Deed

__all__ = [
    "ADD_CRITERION",
    "RENDER_APPROVAL",
    "appended",
    "counts_merge",
    "evidence_of",
    "open_criteria",
    "open_sign_off",
    "proof_of",
    "proven",
    "resolved",
    "signable",
    "strikes",
    "struck",
    "unmet_by",
    "worded",
    "words_checked_with",
]

#: The key of an edit that names one criterion to add, as `appended` does, to those the task holds as it is written.
ADD_CRITERION = "addCriterion"

#: The opening of the criterion a UI task carries for the operator's render approval: it lifts a `standard` default
#: model to `deep` at effort `high`. Merging approves the render: the task actor checks an open one, in any open lane,
#: Review and Needs attention included, once every pull request the task waits for has merged into the default branch.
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


def signable(held: Iterable[Mapping[str, Any]], read: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """The sign-off criterion of `held` that an approval of `read`, its number and text, approves; None when it no
    longer reads so or is no sign-off."""
    for item in held:
        if (item["n"], item["text"]) == (read["n"], read["text"]) and proof_of(item).get("proof") == _SIGN_OFF:
            return item
    return None


def open_sign_off(held: Iterable[Mapping[str, Any]], number: int) -> bool:
    """Whether criterion `number` of `held` is a sign-off neither checked nor struck through."""
    return any(item["n"] == number and proof_of(item).get("proof") == _SIGN_OFF and not resolved(item) for item in held)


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


def strikes(held: Iterable[Mapping[str, Any]], written: Iterable[Mapping[str, Any]]) -> list[int]:
    """The number of each `held` event or sign-off criterion that `written` strikes, or whose strike it rewords."""
    before = {item["n"]: item for item in held}
    return [
        item["n"]
        for item in proven(before.values(), written)
        if (old := before.get(item.get("n"))) and struck(item) and not worded(item) and item["text"] != old["text"]
    ]


def words_checked_with(held: Iterable[Mapping[str, Any]], written: Iterable[Mapping[str, Any]]) -> dict[int, str]:
    """By number, the words `written` checks each `held` word criterion with: a new check's, or a checked one's new
    words."""
    before = {item["n"]: item for item in held}
    return {
        item["n"]: words
        for item in written
        if (old := before.get(item.get("n")))
        and item["checked"]
        and not struck(item)
        and worded(old)
        and worded(item)
        and (words := (item.get("evidence") or {}).get("words"))
        and not (old["checked"] and words == evidence_of(old).get("evidence", {}).get("words"))
    }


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
        # checked before stays checked only as it was met, proof and text, or as a word criterion or a struck one
        same = was_checked and proof_of(old) == proof_of(item)
        same = same and (old["text"] == item["text"] or _strike_note(item["text"]) is not None)
        kept = was_checked and (worded(item) or same)
        if not operator and proof != _WORD and item["checked"] and not kept:
            return "check", item.get("n"), proof
        if _strike_note(item["text"]) == "" and (old is None or old["text"] != item["text"]):
            return "no_reason", item.get("n"), proof
    return None
