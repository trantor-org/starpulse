"""Link, start and session-end requests, and the dispatch that pins a session to a task."""

from collections.abc import Callable, Mapping
from functools import partial
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

from starpulse.actor.adapters.inbound.task_actor_shared import ACTOR, logger
from starpulse.actor.model import derivation
from starpulse.event_log.asks import link_events, session_end_requests, start_intents
from starpulse.event_log.log import events as machine_events

if TYPE_CHECKING:  # annotation only
    from starpulse.actor.adapters.inbound.task_actor import TaskActor
    from starpulse.event_log.writer.writes import PutTaskLink


def _answer_entry(
    ask: Mapping[str, Any], machine: str, event: str, task: str, data: dict[str, Any]
) -> tuple[str, dict[str, Any]]:
    """The event id and the fields of the `machine:events` entry that answers `ask`."""
    event_id = f"{ask.get('source')}/{event}/{ask['request']}"
    return event_id, machine_events.fields_of(machine, event, actor=ACTOR, task=task, event_id=event_id, data=data)


class DispatchMixin:
    def _init_dispatch(
        self,
        answer_link: Callable[..., tuple[str, str, dict[str, Any]]] | None,
        answer_start: Callable[[Mapping[str, Any]], tuple[str, str, dict[str, Any]]] | None,
        answer_switch: Callable[..., tuple[str, str, dict[str, Any]]] | None,
        answered: Callable[[str, dict[str, Any]], None],
    ) -> None:
        self._answer_link = answer_link
        self._answer_start = answer_start
        self._answer_switch = answer_switch
        self._answered = answered

    def link_requested(self: TaskActor, ask: Mapping[str, Any]) -> None:
        """A session's `deliver` asked for a link (a `link-requested` entry's fields): write it only when the session named
        holds the task named, and publish `link-written`, or `link-refused` with its reason and no link, on the task's topic
        (`task.<uuid>.link-written`), naming the ask's `request`. Nothing is answered without a log or a writer."""
        if (answer := self._answer_link) is None:
            return
        moved: list[str] = []
        appended: dict[str, dict[str, Any]] = {}  # the answer the link's own write already logged, by event id

        def beside(write: PutTaskLink, event: str, task: str, data: dict[str, Any]) -> Mapping[str, Any] | None:
            if self._log is None:
                return None
            event_id, fields = _answer_entry(ask, link_events.MACHINE, event, task, data)
            made = self._log.publish_beside(machine_events.STREAM, fields, event_id, write)
            if made is not None and made.get("queued") is not None:
                appended[event_id] = fields
            return made

        try:
            linking = partial(answer, relink=moved.append, beside=beside)
            self._publish_answer(ask, linking, link_events.MACHINE, appended)
        finally:  # after the answer and off this thread: neither this asker nor the next waits for the task's redraw
            for task in moved:  # a lane of its own: the task's own lane can hold a board hook for a minute
                self.queued(f"redraw:{task}", partial(self._feed.relinked, task))

    def start_requested(self: TaskActor, ask: Mapping[str, Any]) -> None:
        """A hand-started session's start command sent a start intent (a `start-requested` entry's fields): adopt the
        session as the task's holder by the dispatch it publishes, once the harness confirms it live, and publish
        `start-adopted`, or `start-refused` with its reason and no holder, on the task's topic, naming the ask's `request`.
        A task a live session holds refuses it; the holder's session end frees it for the intent sent again.

        A `switch` ask moves a held task to a session on another account and is answered the same way, off this thread:
        it waits for that session to start."""
        if ask.get("switch"):
            if switch := self._answer_switch:
                answering = partial(switch, pin=partial(self._dispatch_now, switching=True))
                self.queued(str(ask["task"]), partial(self._publish_answer, ask, answering, start_intents.MACHINE))
        elif answer := self._answer_start:
            self._publish_answer(ask, partial(self._pinned_start, answer), start_intents.MACHINE)

    def session_end_requested(self: TaskActor, signal: Mapping[str, Any]) -> None:
        """A task's session looks ready to end (a `session-end-requested` entry's fields): publish `session-end`, or
        `session-keep` with its reason, and `until` while the operator window keeps it, on the task's topic."""
        self._publish_answer(signal, self._answer_session_end, session_end_requests.MACHINE)

    def _answer_session_end(self: TaskActor, signal: Mapping[str, Any]) -> tuple[str, str, dict[str, Any]]:
        name, data = signal["task"], {"request": signal["request"]}
        with self._lock:
            parked = self._memory.of(name).get("parked_by")
            holder = (self._feed.task(name, lean=True) or {}).get("assignee")
            own = bool(parked and holder) and holder == str(parked[0]).rpartition(":")[2]
            why, until = derivation.session_kept(
                self._port,
                name,
                self._end_lanes,
                signal["idle"],
                signal.get("operator_at"),
                self._wall(),
                float(parked[1]) if own else None,
            )
        if not why:
            return session_end_requests.END, name, data
        window = {} if until is None else {"until": until}
        return session_end_requests.KEEP, name, {**data, "reason": why, **window}

    def _pinned_start(
        self: TaskActor, answer: Callable[[Mapping[str, Any]], tuple[str, str, dict[str, Any]]], ask: Mapping[str, Any]
    ) -> tuple[str, str, dict[str, Any]]:
        # the dispatch's follower pins too late for the answer, and a write it refuses would read as adopted
        event, task, data = answer(ask)
        if event == start_intents.ADOPTED and (why := self._dispatch_now(task, data["session"])):
            return start_intents.REFUSED, task, {**data, "error": why}
        return event, task, data

    def _dispatch_now(self: TaskActor, name: str, session: str, switching: bool = False) -> str:
        # why the dispatch left the session without the task, else empty; a switch moves no parked or reviewed task
        with self._lock:
            agent = self._feed.task(name, lean=True)
            if agent is None:
                return f"{name}: the dispatch was not acted on: no feed row"
            rebind = switching and self._feed.roles.rebinds(agent["state"])
            if why := derivation.undispatched(self._port, agent, session, rebind=rebind):
                return why
            self._memory.keep(name, unpinned=None)
            self.harness_event(name, derivation.SESSION_DISPATCHED, session=session, rebind=rebind)
            why = self._memory.of(name).get("unpinned") or ""
            self._memory.keep(name, unpinned=None)
            return why

    def _publish_answer(
        self: TaskActor,
        ask: Mapping[str, Any],
        answer: Callable[[Mapping[str, Any]], tuple[str, str, dict[str, Any]]] | None,
        machine: str,
        appended: Mapping[str, dict[str, Any]] = MappingProxyType({}),
    ) -> None:
        if answer is None or self._log is None:
            return
        event, task, data = answer(ask)
        event_id, fields = _answer_entry(ask, machine, event, task, data)
        if (logged := appended.get(event_id)) is not None:
            fields = logged
        elif self._log.publish(machine_events.STREAM, fields) is None:
            logger.warning("task actor: the log refused the %s of ask %s", event, ask["request"])
            return
        try:  # the asker waits seconds for it, and the bridge, behind every other event, publishes it later
            self._answered(event_id, fields)
        except Exception:
            logger.warning(
                "task actor: %s of ask %s was not sent ahead of the bridge", event, ask["request"], exc_info=True
            )
