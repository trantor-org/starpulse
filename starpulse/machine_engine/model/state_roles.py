"""Where a lifecycle's points are, read from the roles a machine declares and never from a State's name."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from functools import cached_property
from typing import TYPE_CHECKING, Any

from starpulse.machine_engine.model.board_lanes import status_key

if TYPE_CHECKING:
    from starpulse.machine_engine.model.compiled import Compiled

__all__ = ["StateRoles", "spoken"]


def spoken(key: str) -> str:
    """How a state with no label of its own is named in a task file: its key as words, in any case."""
    return key.replace("_", " ").casefold()


#: The fact the waiting point of the task lifecycle waits on: its Start Criteria met.
_MET = "criteria_met"


#: The meanings `StateRoles.meant` answers a State for.
READY, WAITING, WORKING, REVIEW, ATTENTION = "ready", "waiting", "working", "review", "attention"


@dataclass(frozen=True)
class StateRoles:
    """The States of one machine by role, in the order the machine lists them.

    The engine acts on five meanings (`ready`, `waiting`, `working`, `review`, `attention`), each answering the State
    whose declared `role` is the key `meanings` names for it, and a role no State declares answers none. While
    `meanings` is empty each meaning is the role of the same word, and `waiting` the State that waits for criteria.
    The other points are found by what a State waits on and its place in the machine: `waits` names the facts a State
    waits on, `rests` the States where a lifecycle ends without being final.
    """

    roles: Mapping[str, str | None]
    waits: Mapping[str, Mapping[str, str]]
    rests: Sequence[str] = ()
    hidden: frozenset[str] = frozenset()
    start_is_lane: bool = False
    priorities: Mapping[str, int] = field(default_factory=dict)
    policy: Mapping[str, Any] = field(default_factory=dict)
    labels: Mapping[str, str] = field(default_factory=dict)
    aliases: Mapping[str, str] = field(default_factory=dict)
    sles: Mapping[str, Mapping[str, int]] = field(default_factory=dict)
    meanings: Mapping[str, str] = field(default_factory=dict)

    @classmethod
    def of_machine(cls, compiled: Compiled, meanings: Mapping[str, str] | None = None) -> StateRoles:
        """The roles `compiled` declares, read by the role keys `meanings` names."""
        return cls(
            compiled.roles,
            compiled.waits,
            tuple(compiled.drawing.get("rests", ())),
            compiled.hidden,
            priorities=compiled.priorities,
            policy=compiled.policy,
            labels=compiled.labels,
            aliases=compiled.aliases,
            sles=compiled.sles,
            meanings={} if meanings is None else meanings,
        )

    @cached_property
    def _named(self) -> dict[str, str]:
        named = {state.casefold(): state for state in self.roles} | {spoken(state): state for state in self.roles}
        return named | {label.casefold(): state for state, label in self.labels.items()}

    def names(self) -> dict[str, str]:
        """The key of the State each casefolded name `key_of` answers spells: a label, an alias or a key."""
        return {alias.casefold(): state for alias, state in [*self.aliases.items()][::-1]} | self._named

    def named_key(self, label: object) -> str | None:
        """The key of the State whose label or key `label` is, in any case, or None when it names none."""
        return self._named.get(str(label or "").strip().casefold())

    def key_of(self, label: object) -> str | None:
        """The key of the State `label` names, by its label, a retired name (an alias) or its key in any case, or None when it names none."""
        spelled = str(label or "").strip().casefold()
        return self._named.get(spelled) or next(
            (state for alias, state in self.aliases.items() if alias.casefold() == spelled), None
        )

    def keyed(self, label: object) -> str:
        """The key of the State `label` names, else `label` as spelled, in any case: a State the machine does not draw is named as given."""
        return self.key_of(label) or str(label or "").strip().casefold()

    def finished(self, label: object) -> bool:
        """Whether `label` names the State where the work is done or the one where a task is settled."""
        key = self.key_of(label)
        return key is not None and key in (self.done, self.final)

    def has(self, role: str, state: str | None) -> bool:
        """Whether `state` is the State that holds `role`; false when the machine declares none, whatever `state` is."""
        return state is not None and state == getattr(self, role)

    def label_of(self, key: str | None) -> str:
        """The label a State shows: the one it declares, else its key."""
        return self.labels.get(key or "", key or "")

    def outranks(self, state: str, other: str) -> bool:
        """Whether `state` declares a higher `priority` than `other`: the lane a task's dependencies split it across."""
        return self.priorities.get(state, 0) > self.priorities.get(other, 0)

    @classmethod
    def of_statuses(cls, statuses: Sequence[str]) -> StateRoles:
        """The roles of a board that only lists statuses: the first is initial, the last done, the rest working."""
        ids = [status_key(status) for status in statuses]
        last = len(ids) - 1
        roles = {s: "initial" if i == 0 else "done" if i == last else "working" for i, s in enumerate(ids)}
        return cls(roles, {}, start_is_lane=True, labels=dict(zip(ids, statuses, strict=True)))

    @classmethod
    def of_drawn(cls, machine: Mapping[str, Any]) -> StateRoles:
        """The roles of a drawn machine: each State's declared `role`, else its initial or final flag."""
        return cls(
            {
                s["id"]: s.get("role") or ("initial" if s.get("initial") else "final" if s.get("final") else None)
                for s in machine["states"]
            },
            {},
            labels={s["id"]: s["name"] for s in machine["states"] if s.get("name")},
        )

    def wire(self) -> dict[str, str | list[str] | None]:
        """The roles as the snapshot sends them, for a client that holds no machine to read them from."""
        points = ("initial", "final", "done", "working", "ready", "waiting", "review", "verifying", "attention")
        named = {point: getattr(self, point) for point in points}
        return {**named, "startable": sorted(self.startable), "lanes": list(self.lanes)}

    def _first(self, role: str) -> str | None:
        return next(
            (state for state, declared in self.roles.items() if declared == role and state not in self.hidden), None
        )

    def _waiting_on(self, fact: str) -> str | None:
        return next((state for state, facts in self.waits.items() if fact in facts), None)

    def _key(self, meaning: str) -> str | None:
        return self.meanings.get(meaning) if self.meanings else meaning

    def meant(self, meaning: str) -> str | None:
        """The State the engine's `meaning` names: the first of its role key, else none. With no `meanings`, `waiting`
        is the State that waits for its Start Criteria or dependencies to be met."""
        if meaning == "waiting" and not self.meanings:
            return self._waiting_on(_MET)
        return self._first(key) if (key := self._key(meaning)) else None

    def carrying(self, role: str) -> str:
        """The State a setting's `role` names: the first that declares it, else the State whose key it is."""
        return self._first(role) or role

    @property
    def lanes(self) -> tuple[str, ...]:
        """The open lanes a view draws, in the order the machine lists them: every State but the done, the final, the `rests`, the hidden and, on a machine, the initial.

        A board of statuses alone starts in its first status, which is a lane.
        """
        off = ("done",) if self.start_is_lane else ("initial", "final", "done")
        return tuple(
            state
            for state, role in self.roles.items()
            if role not in off and state not in self.rests and state not in self.hidden
        )

    @property
    def initial(self) -> str | None:
        """Where a task starts."""
        return self._first("initial")

    @property
    def final(self) -> str | None:
        """Where a task is settled for good."""
        return self._first("final")

    @property
    def done(self) -> str | None:
        """Where the work is done, as `resting_end`."""
        return self.resting_end

    @property
    def resting_end(self) -> str | None:
        """Where the work is done: the first State where the lifecycle rests, else, on a board that declares none, the
        one of the role `done`."""
        return next((state for state in self.rests if state not in self.hidden), None) or self._first("done")

    @property
    def working(self) -> str | None:
        """Where a session works a task."""
        return self.meant("working")

    @property
    def verifying(self) -> str | None:
        """Where a merged task rests while its post-merge QA runs: the working State after the first that `rests` omits."""
        key = self._key("working")
        working = [
            state
            for state, role in self.roles.items()
            if key and role == key and state not in self.rests and state not in self.hidden
        ]
        return working[1] if len(working) > 1 else None

    @property
    def ready(self) -> str | None:
        """Where a task waits to be picked up."""
        return self.meant("ready")

    @property
    def waiting(self) -> str | None:
        """Where a task waits on its Start Criteria or dependencies."""
        return self.meant("waiting")

    @property
    def review(self) -> str | None:
        """Where a task waits on its pull request."""
        return self.meant("review")

    @property
    def attention(self) -> str | None:
        """Where a task waits on a person."""
        return self.meant("attention")

    @property
    def startable(self) -> frozenset[str]:
        """The States a session starts a task from: the lanes that are not where a task is created, worked, verified or reviewed."""
        return frozenset(self.lanes) - {self.initial, self.working, self.verifying, self.review}
