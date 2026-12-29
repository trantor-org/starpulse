"""Which JetStream subject, if any, a log entry is published on: `starpulse.<board>.<entity>.<id>.<event>`.

A lane move of the board (`board:lanes`) is `task.<task>.moved`; a CI pipeline's state change (`runs:pipelines`) is
`pipeline.<repository>-<number>.changed`. A machine event (`machine:events`) is `pr.<number>.<event>` when it names a
pull request, else `task.<task>.<event>`; a machine event of a run alone, and every stream not named here, has no
subject. The pull request number comes from the event's `data.pr`, else from the `/pull/<n>` the `ci` machine puts in
its event id, else, for a checks verdict, `CONFLICTED` and `THREADS_CHANGED`, from `data.pull_request`. `<event>` is the event lowercased without a leading `PR_`, so the `pull-request`
machine's `PR_MERGED` and the `ci` machine's `MERGED` are both `merged`. Two machines are the exception: the `pr-checks`
machine's `CHECK_REPORTED` is `pr.<number>.check.<data.name>`, and the `pull-request` machine's checks verdict
(`CHECKS_PENDING`, `CHECKS_PASSED` and `CHECKS_FAILED`) is `pr.<number>.checks.<pending|passed|failing>`.
The `alert` machine's `FIRING` and `RESOLVED`, keyed by the rule as their run, are `alert.<rule>.firing` and `.resolved`.
The `alert-notice` machine's `NOTICE_RECEIVED`, keyed by the digest of the notice as its run, is `alert-notice.<digest>.notice_received`.
The `deploy` machine's `APPLIED`, keyed by the component as its run, is `deploy.<component>.applied`.
The `job` machine's `SUCCEEDED` and `FAILED`, keyed by the job as its run, are `job.<job>.succeeded` and `.failed`.
The `machine-definition` machine's `ACTIVATED`, keyed by the activated machine as its run, is `machine-definition.<machine>.activated`.
The `doc` machine's `ARCHIVED`, keyed by the archived board doc's `doc-N` as its run, is `doc.<doc-N>.archived`.
A `session-line` entry, keyed by the session as its run, is `session.<session>.policy_line` (`event_log.sessions.lines`).
"""

import re
from collections.abc import Callable
from typing import TYPE_CHECKING

from starpulse import contracts
from starpulse.contracts.values.pull_values import CheckState
from starpulse.event_log.log import events
from starpulse.event_log.readers.readers import BRIDGE_STREAMS
from starpulse.event_log.sessions import lines as session_lines
from starpulse.event_log.tasks.incident_scope import GLOBAL, alert_subject, token

if TYPE_CHECKING:
    from starpulse.event_log.log.event_log import Entry

__all__ = ["line_subject", "subject_for"]

STREAMS = BRIDGE_STREAMS
LANES, MACHINE, CLAIMS, PIPELINES = STREAMS
KEY_HEADER = "Starpulse-Key"  # the message header that names the task by its key on a subject that carries its UUID
INCIDENT = "incident."
INCIDENTS = f"{INCIDENT}>"
GLOBAL_INCIDENTS = f"{INCIDENT}{GLOBAL}.>"

_PULL = re.compile(r"/pull/(\d+)")


def stream_subjects(board: str) -> list[str]:
    """The subjects of `board`'s stream: its own and the incidents (`incident.<topic>.<key>`), which a session publishes
    straight to NATS and the stream retains."""
    return [f"starpulse.{board}.>", INCIDENTS]


def wake_subject(board: str) -> str:
    """The core subject outside the stream that `board_subscribe` signals once a session's route is registered."""
    return f"starpulse-wake.{board}"


def pull_number(entry: Entry) -> str | None:
    pr = (entry.fields.get("data") or {}).get("pr")
    if pr:
        return token(pr)
    return pull_of(entry.event_id)


def pull_of(text: str) -> str | None:
    """The number of the `/pull/<n>` link in `text`, or None when it names no pull request."""
    found = _PULL.search(text)
    return found.group(1) if found else None


#: The checks state each `pull-request` checks event publishes as.
_VERDICTS = {
    "checks_pending": CheckState.PENDING,
    "checks_passed": CheckState.PASSED,
    "checks_failed": CheckState.FAILING,
}
#: The `pull-request` events whose producers name the pull request only as `data.pull_request`.
_NAMED_BY_PULL_REQUEST = frozenset({*_VERDICTS, "conflicted", "threads_changed"})


def subject_for(board: str, entry: Entry, uuid_of: Callable[[str], str] = str) -> str | None:
    """The subject of `entry` on `board`, or None when the bridge does not publish it. A task's subjects carry the
    UUID `uuid_of` gives its key, the key itself when it gives none."""
    fields = entry.fields
    if entry.stream == LANES:
        return task_subject(board, uuid_of(str(fields.get("task") or "")), "moved")
    if entry.stream == PIPELINES:
        return f"starpulse.{board}.pipeline.{token(fields['repository'])}-{fields['number']}.changed"
    if entry.stream != MACHINE:
        return None
    event = token(str(fields.get("event") or "").removeprefix("PR_").lower())
    if not event:
        return None
    if fields.get("machine") == session_lines.MACHINE:
        return line_subject(board, str(fields.get("run") or ""))
    if (machine := fields.get("machine")) in ("deploy", "job", events.DEFINITIONS, events.DOCS) and (
        run := token(fields.get("run") or "")
    ):
        return f"starpulse.{board}.{machine}.{run}.{event}"
    if fields.get("machine") == "alert-notice":
        notice = token(fields.get("run") or "")
        return f"starpulse.{board}.alert-notice.{notice}.{event}" if notice else None
    number = pull_number(entry)
    if fields.get("machine") == "alert":
        rule = fields.get("run") or ""
        return alert_subject(board, rule, event) if token(rule) else None
    if fields.get("machine") == "pr-checks":
        named = token((fields.get("data") or {}).get("name") or "")
        if not number:
            return None
        return f"starpulse.{board}.pr.{number}.check.{named}" if event == "check_reported" and named else None
    if fields.get("machine") == "pull-request" and event in _NAMED_BY_PULL_REQUEST:
        number = number or token((fields.get("data") or {}).get("pull_request") or "")
        if number and event in _VERDICTS:
            return f"starpulse.{board}.pr.{number}.checks.{_VERDICTS[event]}"
    if number:
        return f"starpulse.{board}.pr.{number}.{event}"
    return task_subject(board, uuid_of(str(fields.get("task") or "")), event)


def line_subject(board: str, session: str) -> str | None:
    """The subject a line held for `session` is published on. None when there is no session."""
    found = token(session)
    return f"starpulse.{board}.session.{found}.policy_line" if found else None


def task_subject(board: str, task: str, event: str) -> str | None:
    """The subject the bridge publishes `event` of a task on, and files its holder's filter under: `task` is the task's
    UUID, its key when it has none. None when there is no task."""
    found = token(task)
    return f"starpulse.{board}.task.{found}.{token(event)}" if found else None


def payload(entry: Entry) -> bytes:
    """The message body, built through `BridgeMessage` so a subscriber dedupes on `event_id` and reads `fields` as its
    stream's record; a field the record leaves unset stays absent. Raises `ValidationError` naming the field on an
    entry no model defines. `contracts` loads its models on this first read, so a CLI that only needs `token` skips them."""
    body = {"event_id": entry.event_id, "stream": entry.stream, "at": entry.at, "fields": entry.fields}
    return contracts.BridgeMessage.model_validate(body).model_dump_json(exclude_unset=True).encode()


def headers_for(board: str, subject: str, entry: Entry) -> dict[str, str]:
    """The headers of `entry`'s message: `Starpulse-Key` names the task by its key on a task subject."""
    key = str(entry.fields.get("task") or "")
    return {KEY_HEADER: key} if key and subject.startswith(f"starpulse.{board}.task.") else {}
