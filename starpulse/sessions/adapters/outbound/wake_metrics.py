"""`starpulse_wakes_delivered_total{event,lane}` and `starpulse_wake_repeats_total{event,lane}`: the event lines a session received.

The notifier reports each line it posted; one put in a prompt that waits for its session's report, handed to the task
actor, or a session line given to a session in its turn, counts once a session has it (`event_log.asks.prompted`). One
the task actor published to a running session counts as that session line, once. A line counts by its event and the lane of its task now, a holder's wake by the lane delivery judged it by (the task
may leave it while the line is sent), a `moved` line by the lane it moved to, since the board's read side lags a move by a moment (`none` for a subject
no task names, `unknown` when the board's read side is not up yet). A move the session holds only through
`board_subscribe` counts as `moved_subscribed`. A repeat is a line whose subject and payload
(its text without the event id) this session already received, but a `session_settled` or `deliver_finished` line is
compared with its event id, so only the same event delivered again repeats. Nor is a checks verdict a repeat once the
session has heard another verdict of that pull request: checks that fail and pass again on one commit are news. Session
and task ids are in the log line, never a label.
The counters are prometheus_client's, served by the process that counts them (`event_log.metrics.series`). What each session received is kept in the `state` bucket, as digests, written when that set changes, so a
line sent again after a restart still counts as a repeat.
"""

import hashlib
import logging
import re
import threading
from collections.abc import Callable, Sequence

from prometheus_client import Counter, generate_latest

from starpulse.event_log.metrics import series
from starpulse.event_log.state import kept
from starpulse.event_log.state.bucket import Bucket
from starpulse.sessions.ports.notify import Line

logger = logging.getLogger(__name__)

_SEEN_STATE = "bridge.wakes.seen"
_MOVED_TO = re.compile(r"\blane=(\S+)")
#: Deliveries remembered for repeat detection, oldest forgotten first.
_REMEMBERED = 4096


def _parts(subject: str) -> tuple[str, str]:
    """The task a `starpulse.<board>.task.<task>.<event>` subject names, else empty, and its event."""
    parts = subject.split(".")
    return (parts[3] if parts[2:3] == ["task"] and len(parts) > 3 else ""), parts[4] if len(parts) > 4 else "unknown"


def _digest(*words: str) -> str:
    return hashlib.sha256("\0".join(words).encode()).hexdigest()[:16]


class Wakes:
    def __init__(self, state: Bucket, lane_of: Callable[[str], str | None]) -> None:
        """`lane_of` is a task's lane now, None for a task the board holds no open row for, `unknown` is its own to say."""
        self._state, self._lane_of = state, lane_of
        self._registry = series.registry("wakes")
        labels = ["event", "lane"]
        self._delivered = Counter(
            "starpulse_wakes_delivered", "Event lines posted to agent sessions", labels, registry=self._registry
        )
        self._repeats = Counter(
            "starpulse_wake_repeats",
            "Lines the session already received: same subject and payload, a settle or delivery finish the same event",
            labels,
            registry=self._registry,
        )
        self._seen: dict[str, None] = dict.fromkeys(kept.load(state, _SEEN_STATE) or ())
        self._kept = set(self._seen)
        self._counting = threading.Lock()

    def __call__(self, session: str, lines: Sequence[Line]) -> None:
        if not lines:
            return
        try:
            with self._counting:  # the bridge's deliveries and its follower of prompts count on their own threads
                for line in lines:
                    self._record(session, line)
                if self._seen.keys() != self._kept:
                    kept.keep(self._state, _SEEN_STATE, list(self._seen))
                    self._kept = set(self._seen)
        except Exception:
            logger.warning("session %s: the wakes were not counted", session, exc_info=True)

    def exposition(self) -> str:
        return generate_latest(self._registry).decode()

    def _record(self, session: str, line: Line) -> None:
        task, event = _parts(line.subject)
        moved = _MOVED_TO.search(line.payload) if event == "moved" else None
        lane = moved[1] if moved else (line.lane or self._lane_of(task) or "closed") if task else "none"
        if moved and line.asked:  # wanted in any lane, so no holder's wake
            event = "moved_subscribed"
        # a later settle or delivery finish is a new event: its id is in the text, not the payload
        heard = line.text if event in ("session_settled", "deliver_finished") else (line.payload or line.text)
        digest = hashlib.sha256(heard.encode()).hexdigest()[:12]
        key = _digest(session, line.subject, digest)
        stem, _, verdict = line.subject.rpartition(".")
        if stem.endswith(".checks"):  # a verdict's key leads with its pull request's, so another verdict can forget it
            pull = f"{_digest(session, stem)}."
            own = f"{pull}{verdict}."
            for heard in [heard for heard in self._seen if heard.startswith(pull) and not heard.startswith(own)]:
                del self._seen[heard]
            key = own + key
        repeat = key in self._seen
        self._seen.pop(key, None)
        self._seen[key] = None
        if len(self._seen) > _REMEMBERED:
            del self._seen[next(iter(self._seen))]
        self._delivered.labels(event, lane).inc()
        if repeat:
            self._repeats.labels(event, lane).inc()
        logger.info(
            "wake delivered: session=%s task=%s subject=%s payload=%s lane=%s repeat=%s",
            session, task or "-", line.subject, digest, lane, repeat,
        )  # fmt: skip
