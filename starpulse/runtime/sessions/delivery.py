"""The bridge's delivery route to Claude Code sessions: a consumer whose session registered how to reach it is notified.

The composition root joins what two sibling contexts own: the bridge's waiting events and the sessions' registrations
and notifier. Each event becomes one line, with the angle brackets and line breaks of its values removed so a value
cannot close the envelope the notifier wraps it in or span lines.

A move of the session's task to a finished lane never reaches the session: posting it would start a turn and keep an
ending session busy, and resuming an exited one would revive it. The task actor ends the session;
this route runs no end. The registration of a session that ended is removed by `forget_ended`, which the subscriber runs after each lane move.

A move to any other lane whose writer `[bridge] quiet_moves` names for that lane, or one its entry marks `quiet` (a
policy's `post_event` with `wake_holder` false), is acked with no line too, and a batch left with no line notifies
nothing; `self` names the receiving session, matched through the same running-session records as a holder URL. None of
these rules drops a move the session holds only through `board_subscribe`: it asked for each one.

A failing checks verdict whose every failed check `[bridge] quiet_checks` names is acked with no line, unless asked
for through `board_subscribe`: a policy's command answers it and a policy tells the session.

An event the session already received is acked with no line: the server redelivers one whose ack was lost, and a
resume wake heard again would start a turn with nothing to do. What each session heard is kept in the `state` bucket, so a
restarted process holds it too: a resumed session's new consumer replays the last event of each subject. For a session
with no running process the lines are kept before the notifier resumes it, since the resume outlives a restart of
this process and carries them in its start prompt; a resume that fails removes them again.

An ended session of a task is not resumed: the task actor is handed its lines and makes the one start (`handing`). A
session of no task is resumed by the notifier.

A task's session event reaches a session only through a subscription naming that event: one a wildcard such as
`task.<id>.>` covers is acked with no line, since its lines carry nothing to tell one from the next. Any other event
only a wildcard covers is acked with no line once the session heard one on its subject in the same words.

An `incident.<topic>.<key>` event, which the task actor publishes when it opens one (the board-down topic, `starpulse
incident open` itself), is one line naming its owner task and finder and asking the session to judge whether it touches
its own work, parking on the owner at the step that needs the broken thing; one older than `INCIDENT_FRESH_S` and one
whose owner task is done or archived are acked with no line. A consumer hears an incident once, known by its subject and
owner task (a board-down one by its `INCIDENT_FRESH_S` window).

A topic incident (any topic but `global`) that a holder hears only through its kind's `topics` reaches it only while its
task is In Progress with an open pull request, the one state it can block: otherwise it is acked with no line, and an
incident opened while the task was in another lane is not replayed when it returns. `incident.global.>` and a topic the
session subscribed to with `board_subscribe` reach it in every lane but Waiting.

No incident reaches a session whose open tasks are all Waiting, so none resumes or starts one for it: it is acked with no
line. The task actor records a `global` incident's owner as a blocker of each Waiting task instead.

A `pr.<n>.conflicted` event reaches a holder only while its task is In Progress: otherwise it is acked with no line,
unless the session subscribed to it with `board_subscribe`.

A pull request event judged at one head (`data.head`, the `ci` machine's CONFLICTED) is acked with no line once the
store holds a different head for that pull request: a push already answered it, and the bridge's lag or a consumer's
replay would otherwise wake the session to re-check a resolved conflict. A head the store does not know sends the line.
"""

import dataclasses
import hashlib
import json
import logging
import re
import time
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from starpulse.bridge.following.delivery import Event, Route, session_event
from starpulse.bridge.subjects.naming import GLOBAL_INCIDENTS, INCIDENT
from starpulse.bridge.subjects.subscriptions import EXPLICIT
from starpulse.contracts.sessions.signals import CLAUDE_CODE
from starpulse.event_log.asks import start_requests
from starpulse.event_log.log import events as machine_events
from starpulse.event_log.log.event_log import EventLog
from starpulse.event_log.sessions import lines as session_lines
from starpulse.event_log.sessions import tasks as session_tasks
from starpulse.event_log.state.bucket import Bucket
from starpulse.event_log.state.kept import keep, load
from starpulse.harness.adapters.inbound.telemetry import telemetry_log
from starpulse.harness.adapters.outbound.session_exit import ExitWatch, watch_registered
from starpulse.harness.model.harness import ended_id
from starpulse.history.adapters.outbound.session_ledger import SessionLedger
from starpulse.machine_engine.model.state_roles import StateRoles
from starpulse.pulls.ports.stored_pulls import PULL_URL
from starpulse.sessions.adapters.outbound.registry import Registry
from starpulse.sessions.identity import held_tasks, running_session
from starpulse.sessions.ports.harness import SessionHarness
from starpulse.sessions.ports.multiplexer import THIS_MACHINE, MultiplexerError, SessionReach, called_for
from starpulse.sessions.ports.notify import Line, Notifier, Registration

if TYPE_CHECKING:  # annotation only
    from sqlalchemy import Engine

    from starpulse.board.model.board_feed import BoardFeed

__all__ = ["line_for"]

logger = logging.getLogger(__name__)

_FIELDS = ("event", "lane", "task")
_UNSAFE = re.compile(r"[<>\r\n]+")
_VALUE_MAX = 120
_DATA_PAIRS = 20
#: An incident older than this is no news: a new consumer replays the last one of every key, so it is acked unannounced.
INCIDENT_FRESH_S = 6 * 3600
SELF = "self"
#: Keys, not events: most events record two (`_seen_keys`).
_SEEN_MAX = 512
#: The key of the `state` bucket keeping what each session heard, so a restarted process does not send it again, and how many
#: sessions it keeps, the least recently delivered to forgotten first.
_HEARD_STATE = "bridge.delivery.heard"
_SESSIONS_MAX = 256
#: Suffixes of a holder's wake that mean nothing once its task left In Progress.
_HOLDER_WAKES = ("holder_resume", "review_refused")
#: Takes an ended session's lines from the bridge: the session's local id, the origins of its subscription that cover
#: them, the lines and why they wake it. None when the session is no task's, else whether they were taken.
HandOver = Callable[[str, Collection[str], Sequence[Line], str], "bool | None"]


def _value(value: object) -> str:
    """A value cut to `_VALUE_MAX` ends with a digest of the whole, so two long values sharing a head read differently."""
    text = _UNSAFE.sub(" ", str(value)).strip()
    if len(text) <= _VALUE_MAX:
        return text
    return f"{text[:_VALUE_MAX]}~{hashlib.sha256(text.encode()).hexdigest()[:6]}"


def _incident(event: Event) -> dict | None:
    if not event.subject.startswith(INCIDENT):
        return None
    try:
        body = json.loads(event.body)
    except ValueError:
        return None
    return body if isinstance(body, dict) else None


def _stale(event: Event) -> bool:
    body = _incident(event)
    at = body.get("at") if body else None
    return isinstance(at, (int, float)) and time.time() - at > INCIDENT_FRESH_S


def _closed(event: Event, closed: Callable[[str], bool] | None) -> bool:
    body = _incident(event)
    owner = body.get("task") if body else None
    return bool(closed and isinstance(owner, str) and closed(owner))


def _incident_line(event: Event, body: dict) -> Line:
    pairs = [f"{key}={_value(body[key])}" for key in ("task", "finder") if body.get(key)]
    parts = pairs + [f"({_value(body.get('at', ''))})"]
    owner = f"board_park until {_value(body['task'])}" if body.get("task") else "board_park until its owner task"
    judge = f"judge whether it touches your work; if it does, work on to the step that needs it, then {owner}"
    return Line(event.subject, f"{event.subject}: {' '.join(parts)}: {judge}")


def line_for(event: Event) -> Line:
    """`<subject>: <event> <task> <data> (<event id>)`, from the entry the bridge published; an incident, which
    `board_incident` publishes to NATS directly, reads `<subject>: task=<owner task> finder=<session> (<at>): judge …`,
    asking the session to judge its own hold. A `session-line` entry reads as its own text."""
    if (incident := _incident(event)) is not None:
        return _incident_line(event, incident)
    try:
        body = json.loads(event.body)
        fields = body["fields"]
        event_id = body["event_id"]
    except ValueError, KeyError, TypeError:
        return Line(event.subject, event.subject)
    if not isinstance(fields, dict):
        return Line(event.subject, event.subject)
    data = fields.get("data")
    if fields.get("machine") == session_lines.MACHINE and isinstance(data, dict):
        text = str(data.get("text") or "")
        # every line to a session shares one subject, and only the newest of a subject is sent
        return Line(f"{event.subject}.{hashlib.sha256(text.encode()).hexdigest()[:16]}", text)
    # a move's time tells two send-backs to one lane apart
    keys = (*_FIELDS, "time") if event.subject.endswith(".moved") else _FIELDS
    pairs = [(key, fields[key]) for key in keys if fields.get(key)]
    given = [(key, value) for key, value in (data if isinstance(data, dict) else {}).items() if value is not None]
    pairs += given[:_DATA_PAIRS]
    payload = f"{event.subject}: {' '.join(f'{_value(key)}={_value(value)}' for key, value in pairs)}"
    return Line(event.subject, f"{payload} ({_value(event_id)})", payload)


def _moved_fields(event: Event) -> dict | None:
    if not event.subject.endswith(".moved"):
        return None
    try:
        fields = json.loads(event.body)["fields"]
    except ValueError, KeyError, TypeError:
        return None
    return fields if isinstance(fields, dict) else None


def _subscribed(event: Event) -> bool:
    """Whether the session holds `event`'s subject only through `board_subscribe`, so on no claim of its."""
    return event.origins == {EXPLICIT}


def _quieted(
    event: Event, quiet: Mapping[str, Collection[str]], own: str, harness: SessionHarness, roles: StateRoles
) -> bool:
    fields = _moved_fields(event)
    if fields is None or _subscribed(event):
        return False
    if fields.get("quiet") or roles.finished(fields.get("lane")):
        return True
    lane = roles.keyed(fields.get("lane"))
    writers = {writer for setting, named in quiet.items() if roles.keyed(setting) == lane for writer in named}
    if fields.get("actor") in writers:
        return True
    session = str(fields.get("session") or "")
    return SELF in writers and bool(own) and harness.local_id(session) == own


def _scripted(event: Event, quiet_checks: Collection[str]) -> bool:
    """Whether `event` is a failing checks verdict whose every failed check is in `quiet_checks`, and the session did not ask for it."""
    if EXPLICIT in event.origins:
        return False
    try:
        fields = json.loads(event.body)["fields"]
        failed = fields["data"]["failed"] if fields["event"] == "CHECKS_FAILED" else []
    except ValueError, KeyError, TypeError:
        return False
    return bool(failed) and set(failed) <= set(quiet_checks)


def _passed(event: Event, head: Callable[[str, int], str | None] | None) -> bool:
    if head is None:
        return False
    try:
        body = json.loads(event.body)
        judged = body["fields"]["data"]["head"]
    except ValueError, KeyError, TypeError:
        return False
    url = PULL_URL.search(str(body.get("event_id", "")))
    stored = head(url[1], int(url[2])) if url and judged else None
    return bool(stored) and stored != judged


def _held_answer(event: Event) -> bool:
    try:
        return bool(json.loads(event.body)["fields"]["data"].get("held_answer"))
    except ValueError, KeyError, TypeError, AttributeError:
        return False


def _parked(event: Event, lane_of: Callable[[str], str | None] | None, roles: StateRoles) -> bool:
    parts = event.subject.split(".")
    if lane_of is None or roles.working is None or parts[-1] not in _HOLDER_WAKES or len(parts) < 5:
        return False
    lane = lane_of(parts[-2])
    if lane == roles.attention and _held_answer(event):
        return False
    return lane not in (roles.working, "unknown")


def _unblocking(
    event: Event,
    lane_of: Callable[[str], str | None] | None,
    working: str | None,
    open_pull: Callable[[str], bool] | None,
) -> bool:
    """A topic incident the session hears only through its tasks' kind `topics`, none of them In Progress with an open pull request."""
    if lane_of is None or working is None or open_pull is None or not event.subject.startswith(INCIDENT):
        return False
    if event.subject.startswith(GLOBAL_INCIDENTS.removesuffix(">")) or not event.origins or EXPLICIT in event.origins:
        return False
    return not any(lane_of(task) in (working, "unknown") and open_pull(task) for task in event.origins)


def _idle_conflict(event: Event, lane_of: Callable[[str], str | None] | None, working: str | None) -> bool:
    if lane_of is None or working is None or not event.origins or EXPLICIT in event.origins:
        return False
    parts = event.subject.split(".")
    if parts[2:3] != ["pr"] or parts[-1] != "conflicted":
        return False
    return not any(lane_of(task) in (working, "unknown") for task in event.origins)


def _unasked(event: Event) -> bool:
    return not event.named and session_event(event.subject)


def passes_over(event: Event) -> bool:
    """Whether `event` is acked with no line whatever its session's task is: a session event nobody asked for, or an
    incident too old to act on."""
    return _unasked(event) or _stale(event)


def held_back(event: Event, frozen: Callable[[str], bool] | None) -> bool:
    """Whether `event` is feedback on a frozen task, which waits for the unfreeze. Its holder is sent nothing at all
    (`Delivery`), so this holds it for a session that hears the task without holding it."""
    parts = event.subject.split(".")
    return bool(frozen and parts[-1] == "feedback" and len(parts) >= 5 and frozen(parts[-2]))


def _failure_keys(event: Event) -> list[str]:
    # a head's failing verdict is published again, after a reload too: it is news only for another named failure
    try:
        fields = json.loads(event.body)["fields"]
        if fields["event"] != "CHECKS_FAILED":
            return []
        data = fields["data"]
        commit = str(data["key"])
    except ValueError, KeyError, TypeError:
        return []
    named = [f"{commit}:{data['check']}@{data['at']}"] if "check" in data and "at" in data else []
    return [*named, commit]


def _seen_keys(event: Event) -> list[tuple[str, str]]:
    """What hearing `event` records, the first being what a repeat of it is known by. An incident carries no event id:
    it is one per owner task (a board-down one, naming none, is keyed by its time). A failing checks verdict is known
    by its commit and the failure it names, by its commit alone when it names none. Any other is known by its id when a
    subscription names it, else by a digest of its words, and records both: a resubscribe may change which covers it."""
    if (body := _incident(event)) is not None:
        return [(event.subject, str(body.get("task") or body.get("at")))]
    if failures := _failure_keys(event):
        return [(event.subject, failure) for failure in failures]
    try:
        event_id = str(json.loads(event.body)["event_id"])
    except ValueError, KeyError, TypeError:
        return []
    by_id = (event.subject, event_id)
    by_words = (event.subject, hashlib.sha256(line_for(event).payload.encode()).hexdigest()[:16])
    return [by_id, by_words] if event.named else [by_words, by_id]


def _repeat(event: Event, heard: Collection[tuple[str, str]]) -> bool:
    """Whether `heard` holds `event`, or for a board-down incident one of its subject within `INCIDENT_FRESH_S`."""
    keys = _seen_keys(event)
    if not keys or keys[0] in heard:
        return bool(keys)
    body = _incident(event)
    if body is None or body.get("task") or not isinstance(at := body.get("at"), int):
        return False
    return any(
        subject == event.subject and then.isdigit() and abs(at - int(then)) < INCIDENT_FRESH_S
        for subject, then in heard
    )


def _new(events: list[Event], received: Collection[tuple[str, str]]) -> Iterator[Event]:
    """`events` less the repeats of what `received` holds, and what an earlier one of `events` already says."""
    heard = set(received)
    for event in events:
        if not _repeat(event, heard):
            if _incident(event) is not None or not event.named or _failure_keys(event):
                heard.update(_seen_keys(event))
            yield event


def _woke_by(subject: str) -> str:
    """`subject` less its stream and board, and a task's less the task: `task.holder_resume`, `incident.ci.wedged`."""
    parts = subject.split(".")
    if parts[0] != "starpulse":
        return subject
    return f"task.{parts[-1]}" if parts[2:3] == ["task"] else ".".join(parts[2:])


def running(
    harness: SessionHarness,
    routes: SessionReach = THIS_MACHINE,
) -> Callable[[str], bool]:
    """Whether the consumer `name` names, a local session id or a holder URL, has a running process: as its account's
    adapter says for a session one opened, which has none here."""

    def runs(name: str) -> bool:
        session = harness.consumer_id(name) or name
        return routes.runs(session, lambda local: harness.process(local) is not None)

    return runs


def bound_task(engine: Engine, harness: SessionHarness) -> Callable[[str], str | None]:
    """The task the session the consumer `name` names, a local session id or a holder URL, was bound to."""

    def bound(name: str) -> str | None:
        with engine.connect() as db:
            return session_tasks.bound(db, harness.name, harness.consumer_id(name) or name)[0]

    return bound


def session_gone(harness: SessionHarness) -> Callable[[str], bool]:
    """Whether `name` names a session the harness wrote a transcript for that no longer runs: a person's name, with no
    transcript, is never gone. A harness with no process registry (Cursor) says it runs while its transcript is written."""
    alive, identity = running(harness), harness.identity()
    return lambda name: harness.transcript_written(name) is not None and not (alive(name) or identity.live(name))


def only_waiting(feed: Callable[[], BoardFeed | None]) -> Callable[[str], bool]:
    """Whether the session holds open tasks and every one of them is Waiting; False while the board is not built."""

    def waiting(session: str) -> bool:
        if (board := feed()) is None:
            return False
        lanes = {row["state"] for row in held_tasks(board, session) if not board.roles.finished(row["state"])}
        return lanes == {board.roles.waiting}

    return waiting


def held_task(board: BoardFeed, session: str) -> str | None:
    """The open task `session` holds, None for none."""
    return next((row["id"] for row in held_tasks(board, session)), None)


def _continued(
    registry: Registry, harness: SessionHarness, registration: Registration, branch: str
) -> Registration | None:
    # after a branch the process is recorded under the branch's id, and may hold a newer socket than `registration`.
    # Named for the branch, a post it refuses is delivered again: the notifier resumes only a session with no process
    if not branch or not (socket := harness.socket(branch)):
        return None
    branched = registry.get(branch) or registration
    return dataclasses.replace(registration, session=branch, socket=socket, token=branched.token)


def _restart_stops(harness: SessionHarness, state: Bucket, own: str, continuation: Callable[[str], str] | None) -> bool:
    for holder, task in start_requests.restarts(state).items():
        if harness.local_id(holder) == own:
            process = running_session(harness, own, continuation(own) if continuation else "")
            # a restart asked of a busy session stops nothing until it settles; its checkpoint is kept ahead of the stop
            return process is None or not process.busy or start_requests.checkpoint_of(state, task) is not None
    return False


def continuation_of(feed: Callable[[], BoardFeed | None]) -> Callable[[str], str]:
    """The id a branch or resume gave the conversation of a task `session` holds; empty for none, or while the board is
    not built."""

    def of(session: str) -> str:
        if (board := feed()) is None:
            return ""
        return next((later for row in held_tasks(board, session) if (later := board.continuation(row["id"]))), "")

    return of


def successor_of(
    feed: Callable[[], BoardFeed | None], bound: Callable[[str], str | None]
) -> Callable[[str], tuple[str, str] | None]:
    """The session that holds the open task `session` was bound to (`bound_task`) and no longer holds, with the token
    that task's subjects carry; None for none, or while the board is not built. A holder bound to no task is not told
    from `session` under another name, so it is none."""

    def of(session: str) -> tuple[str, str] | None:
        if (board := feed()) is None or not (task := bound(session)):
            return None
        row = board.task(task, lean=True)
        holder = str(row.get("assignee") or "") if row and not board.roles.finished(row["state"]) else ""
        if not holder or holder == session or not bound(holder):
            return None
        if held_task(board, session):  # asked last: it reads every open task
            return None
        return holder, board.uuid_of(task) or task

    return of


def _inherited(events: Sequence[Event], task: str) -> list[Event]:
    """The events waiting on a replaced session as its successor hears them: without the lines meant for the session
    itself, and with each move of `task` as one the successor's own claim brings, so a quiet one stays quiet."""
    return [
        dataclasses.replace(event, origins=event.origins - {EXPLICIT})
        if event.subject.endswith(f".task.{task}.moved")
        else event
        for event in events
        if session_lines.MACHINE not in event.origins
    ]


def handing(
    state: Bucket,
    feed: Callable[[], BoardFeed | None],
    delivered: Callable[[str, Sequence[Line]], None],
) -> HandOver:
    """The `hand_over` of `route`: the events of an ended session go to the task actor under the task it holds, else
    under a task it subscribed as that task's holder and no longer is. None for a session with neither, which the bridge
    resumes itself, and False while the board is not built, so the events are delivered again."""

    def hand(session: str, origins: Collection[str], lines: Sequence[Line], reason: str) -> bool | None:
        if (board := feed()) is None:
            return False
        task = held_task(board, session)
        for origin in () if task else sorted(set(origins) - {EXPLICIT}):
            if (row := board.task(origin, lean=True)) and not board.roles.finished(row["state"]):
                task = row["id"]
                break
        if task is None:
            return None
        start_requests.hand_events(state, task, session, {line.subject: line.text for line in lines}, reason)
        delivered(session, lines)
        return True

    return hand


def _recorded_task(task_of: Callable[[str], str | None] | None, session: str) -> str:
    """The task to record a delivery to `session` under: a fault in finding it never holds the delivery up."""
    try:
        return (task_of(session) if task_of else None) or ""
    except Exception:  # noqa: BLE001 - only the record goes without its task
        logger.warning("session %s: its task was not found for the record", session, exc_info=True)
        return ""


def route(
    registry: Registry,
    notifier: Notifier,
    harness: SessionHarness,
    quiet: Mapping[str, Collection[str]] | None = None,
    head: Callable[[str, int], str | None] | None = None,
    lane_of: Callable[[str], str | None] | None = None,
    open_pull: Callable[[str], bool] | None = None,
    roles: Callable[[], StateRoles] = lambda: StateRoles({}, {}),
    closed: Callable[[str], bool] | None = None,
    frozen: Callable[[str], bool] | None = None,
    state: Bucket | None = None,
    waking: Callable[[str, str | None], None] | None = None,
    waiting: Callable[[str], bool] | None = None,
    hand_over: HandOver | None = None,
    continuation: Callable[[str], str] | None = None,
    routes: SessionReach = THIS_MACHINE,
    quiet_checks: Collection[str] = (),
    successor: Callable[[str], tuple[str, str] | None] | None = None,
    task_of: Callable[[str], str | None] | None = None,
) -> Route:
    """A session with no registration has no route, so its events stay on its consumer. The events of an ended session
    whose task another session holds (`successor`, from `successor_of`) take that session's route, which sends none it
    already heard: nothing is sent to the ended one or left waiting on it. A consumer named for a
    holder URL is the running session the harness resolves it to, which registered
    under its local id. `head` is the
    store's head of a repository's pull request by number, empty or None when it holds none. An event the session
    already received is acked with no line, the last `_SEEN_MAX` of each registered session being remembered, in `state`
    across restarts: the
    server redelivers one whose ack was lost, and a session resumed under a new URL gets a new consumer that replays
    the last of each subject. An event only a wildcard covers counts as received when its words are (`_seen_keys`).
    `lane_of` is a task's lane now: a `holder_resume` or
    `review_refused` for a task not In Progress (a restart redelivers a resume whose ack was lost after the task
    parked; a refusal queued behind a busy holder is moot once the repaired task moved to review) is acked with no
    line, except the resume of an answer that left its sign-off open, whose task stays in Needs attention. `open_pull`
    is whether a task has an open pull request: a topic incident heard only through a kind's `topics` is acked with
    no line unless one of those tasks is In Progress with one. A routed registration is copied to `registry.routed()`, which `forget_ended` clears, so one gone for any
    other cause, across a restart too, is put back from that copy while the harness still reports its session on the
    same socket, else logged once. `roles` are the board machine's, which say where a task is worked and where its work is finished. `frozen` is
    whether a task is frozen: its feedback waits unacked (the server redelivers it) until the
    unfreeze resumes the session. Acked with no line too is a task's session event
    (`tool_used`, `session_stopped`) that reached the consumer only through a wildcard: each is a turn with nothing to
    act on, and only a subscription naming the event asks for it. Before lines resume an ended session, `waking` is
    told that session's local id and what woke it, for the session the resume starts, and None once no new one can be:
    the resume failed, or reopened the session itself. `hand_over` (`handing`) takes the newest line of each subject of
    an ended task session in place of that resume: only the task actor starts a task's session. A session whose process
    runs under the id `continuation` (`continuation_of`) gives it, as after a branch, has not ended: its lines are
    posted to that process. `task_of` is the task a session was bound to, which the calls to its machine are recorded
    under."""
    seen: dict[str, dict[tuple[str, str], None]] = {}
    for session, heard in ((load(state, _HEARD_STATE) if state is not None else None) or {}).items():
        seen[session] = dict.fromkeys((subject, event_id) for subject, event_id in heard["seen"])
    kept = registry.routed()

    def keep_heard() -> None:
        for session in list(seen)[:-_SESSIONS_MAX]:
            del seen[session]
        if state is None:
            return
        try:
            # an earlier release reads `failed`, so a rollback still starts
            keep(state, _HEARD_STATE, {key: {"seen": list(seen[key]), "failed": {}} for key in seen})
        except Exception:  # noqa: BLE001 - the lines are already sent; only a restart would send them again
            logger.warning("what the sessions heard was not kept", exc_info=True)

    def registered(store: Registry, name: str) -> tuple[str, Registration | None]:
        if found := store.get(name):
            return name, found
        local = harness.consumer_id(name)
        return local, store.get(local) if local else None

    runs = running(harness, routes)

    def find(name: str):
        if successor and not runs(name) and (found := successor(name)):
            holder, task = found
            taker = find(holder)
            return taker and (lambda events: taker(_inherited(events, task)))
        key, registration = registered(registry, name)
        if registration is None:
            key, registration = registered(kept, name)
            if registration is None:
                return None
            if not _routes(harness, registration, routes):
                logger.warning("registration %s was routed before and is gone: nothing in this process removed it", key)
                kept.delete(key)
                return None
            registry.put(key, registration)
            logger.warning("registration %s was removed while its session runs: put back", key)
        elif kept.get(key) != registration:
            kept.put(key, registration)

        session, target = registration.session, registration

        def deliver(events: list[Event]) -> bool:
            own = harness.local_id(session)
            # a process about to be stopped, or not yet resumed, takes no event and is resumed by no one else
            if state is not None and _restart_stops(harness, state, own, continuation):
                logger.info("session %s: %s held for its restart", name, ", ".join(event.subject for event in events))
                return False

            def woke(reason: str | None) -> None:
                if waking is not None:
                    waking(own, reason)

            stated = roles()
            received = seen[key] = seen.pop(key, {})
            sent = [
                event
                # a stale incident and a quiet verdict go first, or each records the key a later one to send is known by
                for event in _new(
                    [event for event in events if not _stale(event) and not _scripted(event, quiet_checks)], received
                )
                if not _unasked(event)
                and not _closed(event, closed)
                and not _passed(event, head)
                and not _parked(event, lane_of, stated)
                and not _idle_conflict(event, lane_of, stated.working)
                and not _unblocking(event, lane_of, stated.working, open_pull)
                and not _quieted(event, quiet or {}, own, harness, stated)
            ]
            if waiting and any(event.subject.startswith(INCIDENT) for event in sent) and waiting(session):
                sent = [event for event in sent if not event.subject.startswith(INCIDENT)]
            held = [event for event in sent if held_back(event, frozen)]
            sent = [event for event in sent if event not in held]
            lines = [dataclasses.replace(line_for(event), asked=_subscribed(event)) for event in sent]
            before = dict(received)

            def remember() -> None:
                received.update(dict.fromkeys(seen_key for event in sent for seen_key in _seen_keys(event)))
                for seen_key in list(received)[:-_SEEN_MAX]:
                    del received[seen_key]

            def forget() -> None:
                received.clear()
                received.update(before)
                keep_heard()

            recipient, alive = target, runs(key)
            if (
                lines
                and not alive
                and continuation
                and (found := _continued(registry, harness, target, continuation(own)))
            ):
                recipient, alive = found, True
            # a resume outlives this process: a restart mid-resume must not resend what its start prompt carries
            resuming = bool(lines) and not alive
            if resuming:
                remember()
                keep_heard()
            reason = ", ".join(dict.fromkeys(_woke_by(event.subject) for event in sent))
            taken = None
            try:
                if resuming and hand_over is not None:
                    taken = hand_over(own, {origin for each in sent for origin in each.origins}, lines, reason)
                if taken is None:
                    if resuming:
                        woke(reason)
                    notified = True
                    if lines:
                        with called_for(_recorded_task(task_of, session), "wake"):
                            notified = notifier.notify(recipient, lines)
                else:
                    notified = taken
            except MultiplexerError as down:
                logger.warning("session %s: wake failed: %s", name, down)
                notified = False
            except Exception:
                if resuming:
                    forget()
                    woke(None)
                raise
            if resuming and taken is None and notified and harness.identity().live(own):  # reads the records anew
                woke(None)  # reopened under its own id, which is bound already
            if resuming and not notified:
                forget()
                if taken is None:
                    woke(None)
            elif notified and not resuming:
                remember()
                if sent:
                    keep_heard()
            delivered = notified and not held
            outcome = (
                "held for the freeze"
                if held
                else "quieted, nothing sent"
                if not lines
                else "delivered"
                if delivered
                else "not delivered"
            )
            logger.info("session %s: %s %s", name, ", ".join(event.subject for event in events), outcome)
            return delivered

        return deliver

    return find


def _routes(harness: SessionHarness, registration: Registration, routes: SessionReach) -> bool:
    return bool(
        harness.socket(registration.session) == registration.socket
        or harness.socket_runs(registration.socket)
        or routes.running(registration.session)  # asked last: it calls the session's machine
    )


def forget_ended(
    registry: Registry,
    harness: SessionHarness,
    routes: SessionReach = THIS_MACHINE,
) -> Callable[[Collection[str]], tuple[set[str], set[str]]]:
    """Remove the registration of every session that is not running and is either named by no consumer in `names` or
    has lost its directory, so no resume can reach it (a session on an account's machine is resumed through its adapter,
    wherever its directory is): nothing is delivered to it, and a session that returns
    registers again at its next prompt, where the project's own harness hook registers it. A registration whose socket
    a running process carries stays, whatever id the process holds yet. A routed copy whose session no longer runs on
    its socket is removed too, so nothing puts it back. Answers the registrations just removed, and the `names` no
    registration reaches and no process runs."""
    kept = registry.routed()

    alive = running(harness, routes)

    def reached(name: str) -> bool:
        keys = [key for key in (name, harness.consumer_id(name)) if key]
        return any(store.get(key) for store in (registry, kept) for key in keys) or alive(name)

    def forget(names: Collection[str]) -> tuple[set[str], set[str]]:
        wanted = set(names)
        wanted |= harness.consumer_ids(names)
        removed = set()
        for key in registry.keys():
            registration = registry.get(key)
            if not (
                registration
                and (
                    harness.socket(registration.session)
                    or harness.socket_runs(registration.socket)
                    or (key in wanted and (routes.of(registration.session) or Path(registration.cwd).is_dir()))
                    or routes.running(registration.session)  # asked last: it calls the session's machine
                )
            ):
                logger.info(
                    "registration %s removed: its session is not running and cannot be resumed for a consumer", key
                )
                registry.delete(key)
                removed.add(key)
                if registration:
                    kept.delete(key)  # nothing runs it, so nothing is to put it back
        for key in kept.keys():
            copy = kept.get(key)
            # `find` reads a copy only once the registration is gone, so until then no account's machine is asked
            if copy and registry.get(key) and routes.of(copy.session):
                continue
            if not (copy and _routes(harness, copy, routes)):
                kept.delete(key)
        return removed, {name for name in names if not reached(name)}

    return forget


def exit_watcher(
    log: EventLog,
    registry: Registry,
    harness: SessionHarness,
    holds: Callable[[str], str | None],
    ledger: SessionLedger,
) -> Callable[[], None]:
    """A sync that holds a process descriptor per registered session with a running process: when one exits, a clean
    exit, kill or crash alike, `SESSION_ENDED` lands on the harness machine, under the task `holds` says the session
    holds (the one the actor pinned it to), and names the session so the actor ends its lease."""

    def ended(session: str, pid: int) -> None:
        task = holds(session)
        machine_events.publish(
            "harness",
            "SESSION_ENDED",
            actor="claude-code",
            task=task,
            run=None if task else session,
            event_id=ended_id(session, pid),
            data={"session": session},
            log=log,
        )
        telemetry_log(ledger).close(CLAUDE_CODE, session)

    watch = ExitWatch(ended)

    def sync() -> None:
        registered = (registration.session for key in registry.keys() if (registration := registry.get(key)))
        watch_registered(registered, harness.process, watch.watch)

    return sync
