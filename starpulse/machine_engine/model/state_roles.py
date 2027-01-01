"""Where a lifecycle's points are, read from the roles a machine declares and never from a State's name."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from functools import cached_property
from typing import TYPE_CHECKING, Any

from starpulse.contracts.values.spelling import form, spelled
from starpulse.contracts.values.state_values import Role
from starpulse.machine_engine.model.board_lanes import status_key

if TYPE_CHECKING:
    from starpulse.machine_engine.model.compiled import Compiled

__all__ = ["StateRoles", "spoken"]


def spoken(key: str) -> str:
    """How a state with no label of its own is named in a task file: its key as words, in any case."""
    return key.replace("_", " ").casefold()


#: The meanings `StateRoles.meant` answers a State for.
READY, WAITING, WORKING, REVIEW, ATTENTION = Role.READY, Role.WAITING, Role.WORKING, Role.REVIEW, Role.ATTENTION


@dataclass(frozen=True)
class StateRoles:
    """The States of one machine by role, in the order the machine lists them.

    The engine acts on five meanings (`ready`, `waiting`, `working`, `review`, `attention`), each answering the State
    whose declared `role` is the key `meanings` names for it; a meaning it does not name, or names by a role no State
    declares, answers none. The other points are found by a State's place in the machine: `rests` names the States
    where a lifecycle ends without being final, `finals` the ones flagged final.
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
    finals: Sequence[str] = ()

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
            finals=tuple(state.id for state in compiled.machine.states if state.final),
        )

    @cached_property
    def _named(self) -> dict[str, str]:
        named = {state.casefold(): state for state in self.roles} | {spoken(state): state for state in self.roles}
        return named | {label.casefold(): state for state, label in self.labels.items()}

    @cached_property
    def _exact(self) -> dict[str, str]:
        return {alias.casefold(): state for alias, state in [*self.aliases.items()][::-1]} | self._named

    @cached_property
    def _formed(self) -> dict[str, str]:
        return {form(name): state for name, state in self._exact.items()}

    def names(self) -> dict[str, str]:
        """The key of the State each casefolded name `key_of` answers spells: a label, an alias or a key."""
        return dict(self._exact)

    def named_key(self, label: object) -> str | None:
        """The key of the State whose label or key `label` is, in any case, or None when it names none."""
        return self._named.get(str(label or "").strip().casefold())

    def key_of(self, label: object) -> str | None:
        """The key of the State `label` names, by its label, a retired name (an alias) or its key in any spelling, or None
        when it names none."""
        asked = str(label or "").strip().casefold()
        return self._exact.get(asked) or self._formed.get(form(asked))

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

    def staffed(self, state: str | None) -> bool:
        """Whether `state` is where a session works a task or the task waits on its pull request. Only there do the lines
        held for an ended session start one."""
        return state is not None and state in (self.working, self.review)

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
        roles = {s: Role.INITIAL if i == 0 else Role.DONE if i == last else Role.WORKING for i, s in enumerate(ids)}
        labels = dict(zip(ids, statuses, strict=True))
        # the board is the engine's own drawing, so it names the role its sessions work in
        return cls(
            roles, {}, start_is_lane=True, labels=labels, meanings={Role.WORKING: Role.WORKING}, finals=ids[1:][-1:]
        )

    @classmethod
    def of_drawn(cls, machine: Mapping[str, Any]) -> StateRoles:
        """The roles of a drawn machine: each State's declared `role`, else its initial or final flag."""
        return cls(
            {
                s["id"]: s.get("role")
                or (Role.INITIAL if s.get(Role.INITIAL) else Role.FINAL if s.get(Role.FINAL) else None)
                for s in machine["states"]
            },
            {},
            tuple(machine.get("rests", ())),
            labels={s["id"]: s["name"] for s in machine["states"] if s.get("name")},
            finals=tuple(s["id"] for s in machine["states"] if s.get("final")),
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

    def meant(self, meaning: str) -> str | None:
        """The State the engine's `meaning` names: the first of its role key, else none."""
        return self._first(key) if (key := self.meanings.get(meaning)) else None

    def carrying(self, role: str) -> str:
        """The State a setting's `role` names, in any spelling: the first that declares it, else the State it names."""
        return self._first(spelled(role, filter(None, self.roles.values()))) or self.key_of(role) or role

    @property
    def lanes(self) -> tuple[str, ...]:
        """The open lanes a view draws, in the order the machine lists them: every State but the done, the final, the `rests`, the hidden and, on a machine, the initial.

        A board of statuses alone starts in its first status, which is a lane.
        """
        off = () if self.start_is_lane else (Role.INITIAL, Role.FINAL)
        ends = {*self.rests, *self.finals, *self.hidden}
        return tuple(state for state, role in self.roles.items() if role not in off and state not in ends)

    @property
    def initial(self) -> str | None:
        """Where a task starts."""
        return self._first(Role.INITIAL)

    @property
    def final(self) -> str | None:
        """Where a task is settled for good."""
        return self._first(Role.FINAL)

    @property
    def done(self) -> str | None:
        """Where the work is done, as `resting_end`."""
        return self.resting_end

    @property
    def resting_end(self) -> str | None:
        """Where the work is done: the first State marked as an end, a resting one before a final one, that does not
        settle a task for good."""
        ends = (*self.rests, *self.finals)
        return next((s for s in ends if s not in self.hidden and self.roles.get(s) != Role.FINAL), None)

    @property
    def working(self) -> str | None:
        """Where a session works a task."""
        return self.meant(Role.WORKING)

    @property
    def verifying(self) -> str | None:
        """Where a merged task rests while its post-merge QA runs: the working State after the first that `rests` omits."""
        key = self.meanings.get(Role.WORKING)
        working = [
            state
            for state, role in self.roles.items()
            if key and role == key and state not in self.rests and state not in self.hidden
        ]
        return working[1] if len(working) > 1 else None

    @property
    def ready(self) -> str | None:
        """Where a task waits to be picked up."""
        return self.meant(Role.READY)

    @property
    def waiting(self) -> str | None:
        """Where a task waits on its Start Criteria or dependencies."""
        return self.meant(Role.WAITING)

    @property
    def review(self) -> str | None:
        """Where a task waits on its pull request."""
        return self.meant(Role.REVIEW)

    @property
    def attention(self) -> str | None:
        """Where a task waits on a person."""
        return self.meant(Role.ATTENTION)

    def rebinds(self, state: str | None) -> bool:
        """Whether a dispatch to a task in `state` is a rebind: it leaves a parked or reviewed task where it is."""
        return state in (self.attention, self.review)

    @property
    def startable(self) -> frozenset[str]:
        """The States a session starts a task from: the lanes that are not where a task is created, worked, verified or reviewed."""
        return frozenset(self.lanes) - {self.initial, self.working, self.verifying, self.review}
