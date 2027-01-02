"""The starts waiting for room, the starts that failed and the restarts asked for and the events the bridge handed over: maps
of the `state` bucket (`kept`), an entry per task (per session for a restart, per run for a held one).

Sessions keeps a start it refused for want of room as `waiting`; the task actor sends it once room frees, and the
scheduler leaves it out of Ready work. The scheduler's own pick is a `waiting` start it writes, which the task actor
sends. The task actor keeps a start it could not make as `failed`, which it parks and the scheduler reads for a usage limit. The contexts meet only here, so a refused start waits on an event, never on a clock.
"""

import json
import re
import time
from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any, NamedTuple

from starpulse.event_log.state import kept

if TYPE_CHECKING:  # annotation only
    from starpulse.event_log.state.bucket import Bucket
    from starpulse.event_log.wakes.wake import StopEvent

WAITING = "starts.waiting"
FAILED = "starts.failed"
#: The restarts `POST /api/v1/tasks/{id}:restart` handed the task actor that have not ended: by the session each
#: restarts, the task it was asked on, so one session has one restart under way.
RESTARTS = "restarts.asked"
#: The restarts under way: by task, the checkpoint kept before its session is stopped and withdrawn once
#: the task actor hears that stop. The checkpoint comment is for display only.
CHECKPOINTS = "restarts.checkpoint"
#: The changes of model and effort `POST /api/v1/sessions/{id}:changeProfile` asked for and no start has applied: by
#: task, which one restart or replacement of its holder applies.
PROFILES = "restarts.profile"
#: Each change's `[record, holder]`, apart from it.
HOLDERS = "restarts.holder"
#: The events the bridge handed the task actor in place of resuming an ended session: by task, the `session` they were
#: for, their `lines` and the `reason` a session started with them is bound with, and `held`, the lines `hold_handed` kept
#: for the task.
HANDED = "starts.handed"
#: The waiting runs of a start's actions that a refusal holds up, between tries: by run id, the moment whose retry takes
#: it, empty for a launch's step, which the next try of its start takes.
HELD_RUNS = "starts.held"
#: The scheduler's last start time of each task, one JSON map under one key.
STARTS = "scheduler.starts"
#: The starts that can wait for room, by the verb each carries.
VERBS = ("resume", "revive", "restart", "launch", "policy", "pick", "limit", "ask")

#: Matches how a start refused for want of an account says so, in the built-in starter's words.
NO_ACCOUNT = r"no (?:\S+ )?account has room"
#: Matches how herdr, tmux and the SSH adapter refuse a session's name that is live, and systemd the unit of a workspace
#: still being made.
_UNDER_WAY = (
    r"a live terminal is already named|duplicate session: |starpulse-\S+ is already running"
    r"|was already loaded or has a fragment file"
)
#: A start held up rather than failed: no room for it yet, a locked store, herdr running its most commands at once, an
#: earlier one under way or its session still coming up.
_HELD_UP = (
    rf"{NO_ACCOUNT}|database is locked|is still starting|claim was not recorded|no \w+ headroom|task sessions are live"
    rf"|\d+ execs are running already|has no \S.* yet|is not a session its harness confirms live|{_UNDER_WAY}"
)
_HELD = re.compile(_HELD_UP, re.IGNORECASE)
_SILENT = re.compile(r"did not answer|timed out", re.IGNORECASE)
_TRANSIENT = re.compile(rf"{_SILENT.pattern}|{_HELD_UP}", re.IGNORECASE)


def waiting(state: Bucket) -> dict[str, dict[str, Any]]:
    """Each task whose start waits for room: its `verb` (`resume`, `revive` for the resume of a task sent back with no
    session, `restart`, `launch` for a task the operator moved to In Progress unheld, `policy` for a session a policy's
    `launch` asked for, `pick` for a task the scheduler picked, `limit` for the resume of a session that
    stopped on its account's usage limit, or `ask` for a start `POST /api/v1/tasks/{id}:start` asked for), the `at` it was first refused,
    whether it needs a `slot`, and the `dimension` that was full."""
    return {task: row for task, row in kept.load_map(state, WAITING).items() if isinstance(row, dict)}


def waiting_of(state: Bucket, task: str) -> dict[str, Any] | None:
    """`task`'s row of `waiting`, read alone."""
    row = kept.load(state, kept.key(WAITING, task))
    return row if isinstance(row, dict) else None


def wait(state: Bucket, task: str, row: dict[str, Any]) -> None:
    """Keep `task`'s refused start waiting as `row`."""
    kept.keep_entry(state, WAITING, task, row)


def pick(state: Bucket, task: str, at: float) -> None:
    """Hand the task actor the start of the task the scheduler picked: a `pick` start waiting from `at`, which the actor
    sends once Sessions has room and no live session holds the task. A start already waiting stays: the scheduler may
    have read the waiting starts before the actor kept its own."""
    row = {"verb": "pick", "at": at, "slot": True, "dimension": ""}
    kept.swap_entry(state, WAITING, task, lambda waiting: waiting or row)


def ask(state: Bucket, task: str, **start: str) -> None:
    """Hand the task actor the start `POST /api/v1/tasks/{id}:start` asked for, so the request answers before the session
    launches: an `ask` start waiting from now, whose `start` (`harness`, `mode`, `model`, `effort`, `verb`) the
    actor starts with once there is room."""
    wait(state, task, {"verb": "ask", "at": time.time(), "slot": True, "dimension": "", "start": start})


def ask_restart(state: Bucket, holder: str, task: str) -> bool:
    """Hand the task actor the restart of the session `holder`, asked on `task`; False when one of that session is
    already asked and not yet ended."""
    took = False

    def take(asked: str | None) -> str:
        nonlocal took
        took = asked is None
        return task if asked is None else asked

    kept.swap_entry(state, RESTARTS, holder, take)
    return took


def restart_asked(state: Bucket, holder: str) -> str | None:
    """The task the restart of `holder` not yet ended was asked on, None for none."""
    return kept.load(state, kept.key(RESTARTS, holder))


def restarts(state: Bucket) -> dict[str, str]:
    """Each session whose asked restart has not ended, to the task it was asked on."""
    return kept.load_map(state, RESTARTS)


def restarted(state: Bucket, holder: str) -> None:
    """Take the asked restart of `holder` back: the task actor ended it. A change of pair it did not apply is dropped
    with it, unless it was asked of another holder of the task."""
    task = restart_asked(state, holder)
    if task and (wanted := asked_profile(state, task)) and wanted.holder in ("", holder):
        drop_profile(state, task, wanted)
    kept.keep_entry(state, RESTARTS, holder, None)


class Profile(NamedTuple):
    """A change of pair asked for: the session's record, the harness its `model` and `effort` are in, the reason and the
    `holder` whose restart applies it, empty for one kept with none named."""

    record: str
    harness: str
    model: str
    effort: str | None
    reason: str
    holder: str = ""


def ask_profile(state: Bucket, task: str, wanted: Profile | None) -> None:
    """Keep `wanted` to apply as `task`'s holding session is restarted or replaced, or with None drop the one kept:
    applied, refused, or of a session that no longer holds the task."""
    kept.keep_entry(state, HOLDERS, task, None if wanted is None else [wanted.record, wanted.holder])
    # the five fields the release before unpacks, so the holder stands beside them
    kept.keep_entry(state, PROFILES, task, None if wanted is None else list(wanted[:5]))


def asked_profile(state: Bucket, task: str) -> Profile | None:
    """The change of pair `task` waits to have applied, None for none."""
    found = kept.load(state, kept.key(PROFILES, task))
    if found is None:
        return None
    named = kept.load(state, kept.key(HOLDERS, task))
    # the record is one session's, so a holder named for another record is of an earlier change
    return Profile(*found, named[1] if named and named[0] == found[0] else "")


def drop_profile(state: Bucket, task: str, read: Profile) -> None:
    """Drop the change kept for `task` while it is still `read`: one asked since it was read stays."""
    kept.swap_entry(state, PROFILES, task, lambda row: None if row == list(read[:5]) else row)


def hand_events(
    state: Bucket,
    task: str,
    session: str,
    lines: Mapping[str, str],
    reason: str,
    parts: Mapping[str, Sequence[object]] | None = None,
    lanes: Mapping[str, str] | None = None,
) -> None:
    """Hand the task actor the event `lines` of `task`, by subject, whose ended `session` the bridge leaves alone,
    beside those it has not sent yet: the newest of a subject replaces the one before. Lines `hold_handed` keeps stay
    kept. `parts` are each line's `[payload, asked]` and `lanes`, by text, each judged line's lane, for its count once a
    session has it."""

    def add(row: object) -> dict[str, Any]:
        before = row if isinstance(row, dict) else {"lines": {}}
        kept_parts = {**before.get("parts", {}), **{subject: list(part) for subject, part in (parts or {}).items()}}
        kept_lines = {**before["lines"], **lines}
        judged = {**before.get("lanes", {}), **(lanes or {})}
        return {
            **before,
            "session": session,
            "reason": reason,
            "lines": kept_lines,
            "parts": kept_parts,
            "lanes": {text: lane for text, lane in judged.items() if text in kept_lines.values()},
        }

    kept.swap_entry(state, HANDED, task, add)


def hold_handed(state: Bucket, task: str) -> None:
    """Keep `task`'s handed events for whichever session works it next, which may not be the one they were handed for."""
    kept.swap_entry(
        state, HANDED, task, lambda row: {**row, "held": dict(row["lines"])} if isinstance(row, dict) else row
    )


def handed(state: Bucket) -> dict[str, dict[str, Any]]:
    """Each task with handed events not yet sent, as `hand_events` keeps them."""
    return {task: row for task, row in kept.load_map(state, HANDED).items() if isinstance(row, dict)}


def handed_of(state: Bucket, task: str) -> dict[str, Any] | None:
    """`task`'s row of `handed`, read alone."""
    row = kept.load(state, kept.key(HANDED, task))
    return row if isinstance(row, dict) else None


def handed_sent(state: Bucket, task: str, lines: Mapping[str, str]) -> None:
    """Take `lines` off `task`'s handed events: a newer one handed since they were read stays."""

    def drop(row: object) -> dict[str, Any] | None:
        if not isinstance(row, dict):
            return None
        left = {subject: line for subject, line in row["lines"].items() if lines.get(subject) != line}
        return {**row, "lines": left} if left else None

    kept.swap_entry(state, HANDED, task, drop)


def hold_run(state: Bucket, run: str, moment: str | None) -> None:
    """Keep the run `run` as held up until `moment` takes it again, or with None drop it: it is taken or has ended."""
    kept.keep_entry(state, HELD_RUNS, run, moment)


def held_runs(state: Bucket) -> dict[str, str]:
    """Each held run, to what `hold_run` keeps for it: the moment whose retry takes it, or what a later pass needs."""
    return kept.load_map(state, HELD_RUNS)


def keep_checkpoint(state: Bucket, task: str, checkpoint: str | None) -> None:
    """Keep `checkpoint` as the restart under way on `task`, whose session is about to be stopped, or with None
    withdraw it."""
    kept.keep_entry(state, CHECKPOINTS, task, checkpoint)


def checkpoint_of(state: Bucket, task: str) -> str | None:
    """The checkpoint of the restart under way on `task` whose stop is not yet heard, None for none."""
    return kept.load(state, kept.key(CHECKPOINTS, task))


def follow_restarts(changed: Callable[[], None], state: Bucket, stop: StopEvent) -> None:
    """Call `changed` at each asked restart and once now, for one asked while the actor was down."""
    kept.follow(state, f"{RESTARTS}.>", changed, stop)


def follow_handed(changed: Callable[[], None], state: Bucket, stop: StopEvent) -> None:
    """Call `changed` at each handed event and once now, for one handed while the actor was down."""
    kept.follow(state, f"{HANDED}.>", changed, stop)


def mark_unanswered(state: Bucket, task: str) -> None:
    """Note on `task`'s waiting pick that a start of it was sent and not answered: its session may still be launching."""
    kept.swap_entry(
        state,
        WAITING,
        task,
        lambda row: {**row, "unanswered": True} if isinstance(row, dict) and row.get("verb") == "pick" else row,
    )


def mark_silence_recorded(state: Bucket, task: str) -> None:
    """Note on `task`'s waiting start that a failed run already says its service did not answer."""
    kept.swap_entry(
        state, WAITING, task, lambda row: {**row, "silence_recorded": True} if isinstance(row, dict) else row
    )


def mark_held(state: Bucket, task: str, dimension: str) -> None:
    """Note on `task`'s waiting pick the full `dimension` that holds it, which tells it from one being sent."""
    kept.swap_entry(
        state,
        WAITING,
        task,
        lambda row: {**row, "dimension": dimension} if isinstance(row, dict) and row.get("verb") == "pick" else row,
    )


def mark_harness(state: Bucket, task: str, verb: str, harness: str) -> None:
    """Keep on `task`'s waiting `verb` start the harness it is pinned to now, "" for one that follows the selected one."""

    def mark(row: Any) -> Any:
        if not isinstance(row, dict) or row.get("verb") != verb:
            return row
        rest = {key: value for key, value in row.items() if key != "harness"}
        return {**rest, "harness": harness} if harness else rest

    kept.swap_entry(state, WAITING, task, mark)


def forget_start(state: Bucket, task: str) -> None:
    """Drop `task`'s start time: its pick was withdrawn with no session launched, so it leaves no cooldown. The
    scheduler reads this before it writes the times again."""

    def without(raw: bytes | None) -> bytes | None:
        if raw is None:
            return None
        return json.dumps({name: at for name, at in json.loads(raw).items() if name != task}).encode()

    state.swap(STARTS, without)


def stop_waiting(state: Bucket, task: str, seen: str | None = "") -> None:
    """Take `task`'s waiting start back. A caller that decided from the verb it read, None for none waiting, passes it as
    `seen`, and a start kept under another verb since then stays, whatever wrote it between the read and this delete."""
    if seen == "":
        kept.keep_entry(state, WAITING, task, None)
        return
    kept.swap_entry(
        state, WAITING, task, lambda row: None if (row.get("verb") if isinstance(row, dict) else None) == seen else row
    )


def follow_waiting(changed: Callable[[], None], state: Bucket, stop: StopEvent) -> None:
    """Call `changed` at each change of the waiting starts and once now: a start newly refused holds no slot, so one
    refused before it may now fit."""
    kept.follow(state, f"{WAITING}.>", changed, stop)


def _rows(state: Bucket) -> dict[str, dict[str, Any]]:
    rows = kept.load_map(state, FAILED).items()
    return {task: row if isinstance(row, dict) else {"reason": row} for task, row in rows if row}


def failed(state: Bucket) -> dict[str, str]:
    """Each task whose start could not be made, with the reason; the task actor keeps it as a failed run and takes it back
    once the task is out of the lanes that wait on it."""
    return {task: row["reason"] for task, row in _rows(state).items() if isinstance(row.get("reason"), str)}


def board_faults(state: Bucket) -> frozenset[str]:
    """The tasks of `failed` whose start failed on the board's own fault, not the task's."""
    return frozenset(task for task, row in _rows(state).items() if row.get("board_fault"))


def failed_harnesses(state: Bucket) -> dict[str, str]:
    """The harness each start of `failed` ran on, or asked for, for those that kept one."""
    return {task: row["harness"] for task, row in _rows(state).items() if row.get("harness")}


def fail(state: Bucket, task: str, reason: str, board_fault: bool = False, harness: str = "") -> None:
    """Hand the task actor a start that failed with `reason`: for a `board_fault` it parks the task in Waiting on the next
    deploy, else it keeps the failure as a run a policy's rule reacts to."""
    named = {"harness": harness} if harness else {}
    kept.keep_entry(state, FAILED, task, {"reason": reason, "board_fault": board_fault, **named})


def unkept(state: Bucket) -> dict[str, dict[str, Any]]:
    """Each task of `failed` whose failure is not yet kept as a run, with that failure's row."""
    return {task: row for task, row in _rows(state).items() if not row.get("kept")}


def mark_kept(state: Bucket, task: str, seen: dict[str, Any]) -> None:
    """Note that the failure `seen` of `task` is kept as a run, until a new failure replaces it. One that replaced `seen`
    since it was read stays unkept."""
    kept.swap_entry(
        state, FAILED, task, lambda row: seen | {"kept": True} if row in (seen, seen.get("reason")) else row
    )


def forgive(state: Bucket, task: str) -> None:
    """Take a failed start back: the task moved for it, or it no longer needs one."""
    kept.keep_entry(state, FAILED, task, None)


def silent(text: str) -> bool:
    """Whether `text` names a service that did not answer or timed out."""
    return _SILENT.search(text) is not None


def transient(text: str) -> bool:
    """Whether `text` names the board or the terminal not answering or timing out, no room for the
    process, a locked store, an earlier start of the task still under way, a started session whose claim was dropped, or a
    pane whose harness has not yet confirmed its id live (a fresh Cursor pane's conversation id, or any session the
    board's own live check has not caught up to): the next start may pass, so neither the scheduler nor the task
    actor parks the task on it, and the scheduler keeps retrying the one task rather than moving to the next Ready
    one each round."""
    return _TRANSIENT.search(text) is not None


def held_up(text: str) -> bool:
    """Whether `text` refuses a start only for now, for want of room, on a locked store or while the task's session comes
    up. A service that did not answer is not one: a policy's start fails on it, where `transient` has any other start sent
    again."""
    return _HELD.search(text) is not None


def held_elsewhere(text: str) -> bool:
    """Whether `text` refuses a start because another running session already holds the task: the task is running, so
    nothing failed, and a start sent again would only be stopped the same way."""
    return "is held by running session" in text


_FINISHED = "is finished, so no session starts for it"


def finished_refusal(task: str) -> str:
    """What refuses a start of `task` once it has finished, which `refused_finished` reads."""
    return f"{task} {_FINISHED}"


def refused_finished(text: str) -> bool:
    """Whether `text` is a `finished_refusal`: the task finished while its start was on the way, so nothing failed and no
    failed start is kept."""
    return _FINISHED in text


def moot(text: str) -> bool:
    """Whether `text` refuses a start there is nothing left to make: another running session holds the task
    (`held_elsewhere`), or it finished (`refused_finished`)."""
    return held_elsewhere(text) or refused_finished(text)


def follow_failed(failed: Callable[[], None], state: Bucket, stop: StopEvent) -> None:
    """Call `failed` at each failed start and once now, for a start that failed while the actor was down."""
    kept.follow(state, f"{FAILED}.>", failed, stop)
