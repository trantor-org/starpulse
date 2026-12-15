"""Link and start requests, and the dispatch that pins a session to a task."""

from collections.abc import Callable, Mapping
from functools import partial
from typing import TYPE_CHECKING, Any

from starpulse.actor.adapters.inbound.task_actor_shared import ACTOR, logger
from starpulse.actor.model import derivation
from starpulse.event_log import events as machine_events
from starpulse.event_log import link_events, start_intents

if TYPE_CHECKING:  # annotation only
    from starpulse.actor.adapters.inbound.task_actor import TaskActor


class DispatchMixin:
    def _init_dispatch(
        self,
        answer_link: Callable[[Mapping[str, Any]], tuple[str, str, dict[str, Any]]] | None,
        answer_start: Callable[[Mapping[str, Any]], tuple[str, str, dict[str, Any]]] | None,
        answered: Callable[[str, dict[str, Any]], None],
    ) -> None:
        self._answer_link = answer_link
        self._answer_start = answer_start
        self._answered = answered

    def link_requested(self: TaskActor, ask: Mapping[str, Any]) -> None:
        """A session's `deliver` asked for a link (a `link-requested` entry's fields): write it only when the session named
        holds the task named, and publish `link-written`, or `link-refused` with its reason and no link, on the task's topic
        (`task.<uuid>.link-written`), naming the ask's `request`. Nothing is answered without a log or a writer."""
        self._publish_answer(ask, self._answer_link, link_events.MACHINE)

    def start_requested(self: TaskActor, ask: Mapping[str, Any]) -> None:
        """A hand-started session's `agent-cmd start` sent a start intent (a `start-requested` entry's fields): adopt the
        session as the task's holder by the dispatch it publishes, once the harness confirms it live, and publish
        `start-adopted`, or `start-refused` with its reason and no holder, on the task's topic, naming the ask's `request`.
        A task a live session holds refuses it; the holder's session end frees it for the intent sent again."""
        if answer := self._answer_start:
            self._publish_answer(ask, partial(self._pinned_start, answer), start_intents.MACHINE)

    def _pinned_start(
        self: TaskActor, answer: Callable[[Mapping[str, Any]], tuple[str, str, dict[str, Any]]], ask: Mapping[str, Any]
    ) -> tuple[str, str, dict[str, Any]]:
        # the dispatch's follower pins too late for the answer, and a write it refuses would read as adopted
        event, task, data = answer(ask)
        if event == start_intents.ADOPTED and (why := self._dispatch_now(task, data["session"])):
            return start_intents.REFUSED, task, {**data, "error": why}
        return event, task, data

    def _dispatch_now(self: TaskActor, name: str, session: str) -> str:
        # why the dispatch left the session without the task, else empty
        with self._lock:
            agent = self._feed.task(name, lean=True)
            if agent is None:
                return f"{name}: the dispatch was not acted on: no feed row"
            if why := derivation.undispatched(self._port, agent, session, rebind=False):
                return why
            self._memory.keep(name, unpinned=None)
            self.harness_event(name, derivation.SESSION_DISPATCHED, session=session)
            why = self._memory.of(name).get("unpinned") or ""
            self._memory.keep(name, unpinned=None)
            return why

    def _publish_answer(
        self: TaskActor,
        ask: Mapping[str, Any],
        answer: Callable[[Mapping[str, Any]], tuple[str, str, dict[str, Any]]] | None,
        machine: str,
    ) -> None:
        if answer is None or self._log is None:
            return
        event, task, data = answer(ask)
        event_id = f"{ask.get('source')}/{event}/{ask['request']}"
        fields = machine_events.fields_of(machine, event, actor=ACTOR, task=task, event_id=event_id, data=data)
        if self._log.publish(machine_events.STREAM, fields) is None:
            logger.warning("task actor: the log refused the %s of ask %s", event, ask["request"])
            return
        try:  # the asker waits seconds for it, and the bridge, behind every other event, publishes it later
            self._answered(event_id, fields)
        except Exception:
            logger.warning(
                "task actor: %s of ask %s was not sent ahead of the bridge", event, ask["request"], exc_info=True
            )
