"""The event lines put in a session's prompt, kept in the `state` bucket until that session reports a start, which is
when it has them: a terminal that ends before it ran its prompt loses nothing.

`PROMPTED` holds, by task for a start the task actor made and by session for a chat the bridge reopened itself, the
prompt's `lines` by subject, each `[text, payload, asked]`, the time `at` it was sent, `tries`, the prompts those lines
have been in, and by session the first start it reported (`heard`) and the first end (`ended`) since. A report is of
this prompt only when its session is the prompt's and had not ended: a later one is of a prompt without these lines.
A task's prompt names its `session` once the start answers, which may be after that session reported. A reopened
chat's keeps in `done` the texts by subject it already has. `HAD` holds by session the lines it has, for the bridge to
count.

The lane delivery judged a holder's wake by is kept apart from the line's row, as `lanes` by the line's text: the
previous release reads the rows by position, and a lane kept under the text is never another line's. A record's are its
`lanes`, and those of `HAD` are `LANES` by session, written before the rows.
"""

from collections.abc import Callable, Mapping, Sequence
from functools import partial
from typing import TYPE_CHECKING, Any

from starpulse.event_log.asks import start_requests
from starpulse.event_log.state import kept

if TYPE_CHECKING:  # annotation only
    from starpulse.event_log.state.bucket import Bucket
    from starpulse.event_log.wakes.wake import StopEvent

PROMPTED = "lines.prompted"
HAD = "lines.had"
LANES = "lines.lanes"
#: What a `Resume` answers for lines it published to a running session as a session line, whose delivery counts them.
SESSION_LINE = "session-line"

#: By subject, each line's `[text, payload, asked]`.
Lines = Mapping[str, Sequence[Any]]
#: Counts the lines a session has, each `[subject, text, payload, asked, lane]`.
Count = Callable[[str, list[list[Any]]], None]


def of(state: Bucket, key: str) -> dict[str, Any] | None:
    """The prompt kept under the task or session `key`, None for none."""
    record = kept.load(state, kept.key(PROMPTED, key))
    return record if isinstance(record, dict) else None


def keep(state: Bucket, key: str, record: dict[str, Any] | None) -> None:
    kept.keep_entry(state, PROMPTED, key, record)


def carries(record: Mapping[str, Any] | None, texts: Mapping[str, str]) -> bool:
    """Whether the prompt `record` keeps holds each line of `texts`, by subject."""
    return record is not None and all(
        subject in record["lines"] and record["lines"][subject][0] == text for subject, text in texts.items()
    )


def sent(
    state: Bucket,
    key: str,
    lines: Lines,
    at: float,
    done: Mapping[str, str] | None = None,
    lanes: Mapping[str, str] | None = None,
) -> None:
    """Keep `lines` as put in the prompt of `key` at `at`, beside `done`, the texts by subject it already had, and
    `lanes`, each judged line's by its text."""
    before = of(state, key)
    again = before is not None and carries(before, {subject: line[0] for subject, line in lines.items()})
    record = {"lines": {subject: list(line) for subject, line in lines.items()}, "at": at}
    record["tries"] = before["tries"] + 1 if again else 1
    keep(state, key, record | ({"done": dict(done)} if done else {}) | ({"lanes": dict(lanes)} if lanes else {}))


def had(state: Bucket, session: str, lines: Lines, lanes: Mapping[str, str] | None = None) -> None:
    """`session` has `lines`: have the bridge count them, each judged one by its lane of `lanes`, by text."""
    judged = {line[0]: lanes[line[0]] for line in lines.values() if line[0] in lanes} if lanes else {}
    if judged:  # before the rows, whose write is what the count follows
        kept.swap_entry(state, LANES, session, lambda before: {**(before or {}), **judged})
    rows = [[subject, *line] for subject, line in lines.items()]
    kept.swap_entry(state, HAD, session, lambda before: [*(before or []), *rows])


def forwarded(state: Bucket, task: str, lines: Lines) -> None:
    """Take `lines` of `task` off its handed events and keep no prompt of them: they are carried from here."""
    start_requests.handed_sent(state, task, {subject: line[0] for subject, line in lines.items()})
    keep(state, task, None)


def took(state: Bucket, task: str, session: str, lines: Lines, lanes: Mapping[str, str] | None = None) -> None:
    """`session` has `lines` of `task`: count them and take them off the task's handed events."""
    had(state, session, lines, lanes)
    forwarded(state, task, lines)


def _first(record: dict[str, Any], mark: str, session: str, at: float) -> dict[str, Any]:
    """`record` with the first time `session` did `mark` since the prompt was sent; one before is of an earlier one."""
    if at < record["at"]:
        return record
    times = record.get(mark, {})
    return {**record, mark: {**times, session: min(at, times.get(session, at))}}


def _settle(state: Bucket, task: str, change: Callable[[dict[str, Any]], dict[str, Any]]) -> None:
    """Apply `change` to the prompt kept for `task`, and take its lines once the session it names has reported it."""
    claimed: list[dict[str, Any]] = []

    def swap(record: Any) -> Any:
        claimed.clear()  # a swap another write beat is run again
        if not isinstance(record, dict):
            return record
        record = change(record)
        session = record.get("session", "")
        heard = record.get("heard", {}).get(session)
        if heard is None or heard > record.get("ended", {}).get(session, heard):
            return record
        claimed.append(record)
        return None

    kept.swap_entry(state, PROMPTED, task, swap)
    for record in claimed:
        had(state, record["session"], record["lines"], record.get("lanes"))
        start_requests.handed_sent(state, task, {subject: line[0] for subject, line in record["lines"].items()})


def named(state: Bucket, task: str, session: str) -> None:
    """The prompt kept for `task` is `session`'s."""
    _settle(state, task, lambda record: {**record, "session": session})


def ended(state: Bucket, key: str, session: str, at: float) -> None:
    """`session` ended at `at`: no start it reports after that is of the prompt kept under `key`."""

    def swap(record: Any) -> Any:
        return _first(record, "ended", session, at) if isinstance(record, dict) else record

    kept.swap_entry(state, PROMPTED, key, swap)


def reported(state: Bucket, session: str, task: str | None, at: float) -> None:
    """`session`, of `task`, reported a start at `at`: it has each line of its own prompt sent by then. A chat the bridge
    reopened keeps its record, the lines now `done`, for the notifier to find at the events' next delivery."""
    if task:
        _settle(state, task, partial(_first, mark="heard", session=session, at=at))
    record = of(state, session)
    if record and record["lines"] and record["at"] <= at <= record.get("ended", {}).get(session, at):
        had(state, session, record["lines"], record.get("lanes"))
        done = record.get("done", {}) | {subject: line[0] for subject, line in record["lines"].items()}
        keep(state, session, {**record, "lines": {}, "done": done})


def _drop(counted: int, rows: Any) -> list[Any] | None:
    return (rows or [])[counted:] or None


def _uncounted(texts: set[str], lanes: Any) -> dict[str, str] | None:
    return {text: lane for text, lane in (lanes or {}).items() if text not in texts} or None


def _count(count: Count, state: Bucket) -> None:
    for session, rows in kept.load_map(state, HAD).items():
        lanes = kept.load(state, kept.key(LANES, session)) or {}
        count(session, [[*row, lanes.get(row[1], "")] for row in rows])
        if lanes:
            kept.swap_entry(state, LANES, session, partial(_uncounted, {row[1] for row in rows}))
        # the rows only grow until taken here, so the first of them are the ones counted
        kept.swap_entry(state, HAD, session, partial(_drop, len(rows)))


def follow_had(count: Count, state: Bucket, stop: StopEvent) -> None:
    """Call `count` for the lines each session has, once now and at each one more."""
    kept.follow(state, f"{HAD}.>", partial(_count, count, state), stop)
