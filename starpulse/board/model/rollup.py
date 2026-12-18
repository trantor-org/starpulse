"""What the board reads of a pull request everywhere: its checks status, derived from the required checks of its current
head, and the fields of its stored verdict the record itself holds newer."""

from collections.abc import Mapping, Sequence
from typing import Any


def held_verdict(verdict: Mapping[str, Any], state: str, draft: bool) -> dict[str, Any]:
    """`verdict` with the state and draft flag its record holds. A webhook or a read writes those on the record with no
    machine event, so the events' verdict can trail them. A merge is final."""
    return dict(verdict) if verdict["state"] == "merged" else {**verdict, "state": state.lower(), "draft": draft}


def checks_verdict(
    state: str, checks: str, head: str, posted: Mapping[str, Any] | None, required: Sequence[Mapping[str, Any]]
) -> str:
    """The one checks status of a pull request: as stored once it is merged or closed; while open, the state of the
    `pr-checks` result `{sha, state}` of its current head (`passed` is `pass`), and `pending` with one of another
    head. That result counts every required check and commit status of that head alone, so a failure of an earlier
    head or of a check not required never moves it, and a required check not yet posted keeps it pending.
    A record no result ever reached (`posted` None) is `failing` if a stored `required` check failed, else `pending`:
    the stored checks never name the base's required set, so only a result says `pass`; a result, even of another head,
    outvotes them."""
    if state != "OPEN":
        return checks
    if not head:
        return "pending"
    if posted is None:
        return "failing" if any(check["result"] == "failing" for check in required) else "pending"
    if posted.get("sha") != head:
        return "pending"
    return {"passed": "pass", "failing": "failing"}.get(str(posted.get("state")), "pending")
