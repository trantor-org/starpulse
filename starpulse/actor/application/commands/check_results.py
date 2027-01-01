"""Keep what a policy command naming a `result` printed, bound to the pull request and head it judged."""

import uuid
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from starpulse.board.model.writes import chain_depth
from starpulse.contracts.values.record import REASON_CAP
from starpulse.contracts.values.store_values import CheckVerdict
from starpulse.event_log.store.check_results import CheckResults

#: The most bytes of stdout a result is read from.
OUTPUT_CAP = 64 * 1024
_UNREPORTED = "the command has not reported a result"
_CUT_OFF = "a restart cut the command off before it reported a result"
_OWN_BRANCH = "the project folder holds the branch under judgement, so it cannot judge it"
#: Prints the checked-out branch, then each head `$@` names that the checkout holds; nothing outside a repository.
_CHECKED_OUT = 'git rev-parse --abbrev-ref HEAD; for head; do git merge-base --is-ancestor "$head" HEAD && echo "$head"; done; true'

#: Runs an argv where the result command runs: why it failed, or None, and its stdout.
Ran = Callable[[Sequence[str]], tuple[str | None, str]]


class _Printed(BaseModel):
    """The one JSON object a result command prints on stdout."""

    model_config = ConfigDict(extra="forbid", strict=True)

    name: str
    verdict: Literal["PASS", "FAIL"]
    details: str | None = None
    headSha: str = Field(min_length=1)


def _refused(pulls: Sequence[Mapping[str, Any]], ran: Ran) -> str | None:
    """Why the command may not judge `pulls` where it would run: that checkout holds an open one's branch or head."""
    open_ = [pull["verdict"] for pull in pulls if pull["state"] == "OPEN"]
    if not open_:
        return None
    failed, printed = ran(["sh", "-c", _CHECKED_OUT, "sh", *(each["head"] for each in open_ if each["head"])])
    if failed is not None:
        return failed
    branch, *held = printed.split() or [""]
    own = any(each["head"] in held or (each["branch"] and each["branch"] == branch != each["base"]) for each in open_)
    return _OWN_BRANCH if own else None


def _read(name: str, failed: str | None, printed: str) -> _Printed | str:
    """The result `printed`, or why the run gave none."""
    if failed is not None:
        return failed
    if len(printed.encode()) > OUTPUT_CAP:
        return f"stdout is over {OUTPUT_CAP} bytes"
    try:
        result = _Printed.model_validate_json(printed.strip())
    except ValidationError as exc:
        error = exc.errors()[0]
        return f"stdout is not the result object: {'.'.join(map(str, error['loc']))} {error['msg']}"[:REASON_CAP]
    return result if result.name == name else f"stdout names `{result.name}`, not `{name}`"[:REASON_CAP]


def judge(
    store: CheckResults,
    task_id: str,
    name: str,
    pulls: Sequence[Mapping[str, Any]],
    command: Sequence[str],
    ran: Ran,
) -> str | None:
    """Run `command`, of the result `name`, for the task `task_id`, which delivers `pulls`, and keep what it printed;
    why it gave no result, or None. Each pull request that may count a result of the name reads `ERROR` from before the
    run, so one cut off leaves no earlier result counting."""
    by_key = {(pull["repo"], pull["number"]): pull for pull in pulls}
    heads = {key: pull["verdict"]["head"] or None for key, pull in by_key.items()}
    opened = [key for key, pull in by_key.items() if pull["state"] == "OPEN"]
    # the open ones, and any an earlier result is for: merged, closed or no longer delivered, it may still count that one
    counting = store.held_by(task_id, name) | {key: heads[key] for key in opened}
    held = {key: (str(uuid.uuid7()), head) for key, head in (counting or {None: None}).items()}

    def row(ident: str, key: tuple[str, int] | None, verdict: str, head: str | None, details: str | None) -> dict:
        named = {"id": ident, "task_id": task_id, "pull": key, "name": name}
        return named | {"verdict": verdict, "head_sha": head, "details": details}

    def errors(why: str) -> list[dict]:
        return [row(ident, key, CheckVerdict.ERROR, head, why) for key, (ident, head) in held.items()]

    store.keep(errors(_UNREPORTED))
    result = _refused(pulls, ran) or _read(name, *ran(command))
    if isinstance(result, str):
        store.keep(errors(result), depth=chain_depth())
        return result
    # the request whose head it reports, else the only open one, whose head may be on its way
    judged = [key for key, head in heads.items() if head == result.headSha] or (opened if len(opened) == 1 else [])
    kept = []
    for key in judged or [None]:
        ident = held.pop(key)[0] if key in held else str(uuid.uuid7())
        kept.append(row(ident, key, result.verdict, result.headSha, result.details))
    # a run that judged one request restores the others' earlier results; an open one stays `ERROR` unless an open one
    # was judged, and every one does when the result is no request's
    missed = set(opened).isdisjoint(judged)
    dropped = [key for key in held if judged and not (missed and key in opened)]
    gone = [held.pop(key)[0] for key in dropped]
    missing = errors(f"the result is for `{result.headSha}`, not this pull request's head"[:REASON_CAP])
    store.keep(kept + missing, gone, depth=chain_depth())
    return None


def close_cut_off(store: CheckResults) -> None:
    """Record as an `ERROR` result each run a restart cut off before it reported, so the policies waiting on it run."""
    for rows in store.holding(_UNREPORTED):
        store.keep([each | {"details": _CUT_OFF} for each in rows], depth=0)
