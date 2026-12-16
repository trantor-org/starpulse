"""What the actor keeps of a task between events, all on the task's record (`TaskMemory`): a restart reads it back."""

from typing import TYPE_CHECKING, Any

from starpulse.actor.model.derivation import SessionEvent
from starpulse.pulls.adapters.inbound.task_memory import digest

if TYPE_CHECKING:  # annotation only
    from starpulse.actor.adapters.inbound.task_actor import TaskActor


class MemosMixin:
    def _was_tried(self: TaskActor, name: str, sent: Any) -> bool:
        """Whether the move last sent for the task was `sent`: the same facts are not tried twice."""
        return self._memory.of(name).get("tried") == digest(sent)

    def _try(self: TaskActor, name: str, sent: Any) -> None:
        self._memory.keep(name, tried=digest(sent))

    def _untry(self: TaskActor, name: str) -> None:
        self._memory.keep(name, tried=None)

    def _newly(self: TaskActor, name: str, key: str, value: Any) -> bool:
        """Keep `value` under `key` of the task's memory, and say whether it is not the one already kept."""
        if self._memory.of(name).get(key) == (kept := digest(value)):
            return False
        self._memory.keep(name, **{key: kept})
        return True

    def _session_of(self: TaskActor, name: str) -> SessionEvent | None:
        """The newest harness event of the task's session that made a row, the session record the session facts read."""
        raw = self._memory.of(name).get("session_event")
        return None if raw is None else SessionEvent(*raw)

    def _sent_row(self: TaskActor, name: str, fact: str, sent: Any) -> bool:
        """Mark the session row `fact` carried out on `sent`, and say whether it was not already."""
        rows = self._memory.of(name).get("session_sent") or {}
        if rows.get(fact) == (kept := digest(sent)):
            return False
        self._memory.keep(name, session_sent={**rows, fact: kept})
        return True

    def _unsend_row(self: TaskActor, name: str, fact: str) -> None:
        rows = self._memory.of(name).get("session_sent") or {}
        if fact in rows:
            self._memory.keep(name, session_sent={key: value for key, value in rows.items() if key != fact} or None)

    def _holding(self: TaskActor, flag: str) -> set[str]:
        """The open tasks whose memory holds `flag`, from one read of every memory when the board gives one."""
        kept = self._memories() if self._memories else {}
        return {
            name for name in list(self._open.seen) if flag in (kept[name] if name in kept else self._memory.of(name))
        }
