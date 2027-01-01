"""What a task write must pass before it lands, judged by the Board crate as the store's writer judges it.

The crate holds the rules; this module hands it a write and answers what a rule reads beyond it. An adapter writes only
when `Judge.verdict` lands, and the writer judges the same write again over the store as it stands."""

import json
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any

import _starpulse_board

from starpulse.board.model.bindings import Hold, Policy, guards_of, write_hooks
from starpulse.board.model.cells import Cells, Effect, render_approval_of
from starpulse.board.model.writes import Written

__all__ = ["Judge", "awaits_merge", "compiled", "compiled_guards", "unruled"]


def _sent(document: object) -> str:
    return json.dumps(document, default=str)


def made_edit(write: str, record: Mapping[str, Any], held: Mapping[str, Any]) -> dict[str, Any]:
    """The crate's edit `write` (the writer's `edit_task` record) makes on a task's `record` and `held` state: the
    `events` it appends, and the task `earlier`, `after` and `typed` as the rules judge it. A change the task does not
    take raises ValueError."""
    return json.loads(_starpulse_board.made_edit(write, _sent(dict(record)), _sent(dict(held))))


def park_plan(db: object, write: str, record: Mapping[str, Any], held: Mapping[str, Any]) -> dict[str, Any]:
    """The park of the edit `write` (the writer's `edit_task` record), planned over a task's `record` and `held` state
    and the store `db` reads the rest of: the `changes`, `comment` and `events` it adds, or `{refused, ...}`."""
    return json.loads(_starpulse_board.park_plan(db, write, _sent(dict(record)), _sent(dict(held))))


def move_plan(write: str, record: Mapping[str, Any], held: Mapping[str, Any]) -> dict[str, Any]:
    """The move of the edit `write` (the writer's `edit_task` record), planned over a task's `record` and `held` state:
    the `changes`, `comments` and `requested` request it leaves and the `trials` the rules judge, or `{refused, ...}`."""
    return json.loads(_starpulse_board.move_plan(write, _sent(dict(record)), _sent(dict(held))))


def reopen_plan(db: object, write: str, held: Mapping[str, Any]) -> dict[str, Any]:
    """The reopen of the edit `write` (the writer's `edit_task` record), planned over a task's `held` state and the store
    `db` reads the rest of: the `status` it lands in and whether that is `working`, or `{refused, ...}`."""
    return json.loads(_starpulse_board.reopen_plan(db, write, _sent(dict(held))))


def compiled_guards(guards: Sequence[Mapping[str, Any]], holds: Sequence[Hold] = ()) -> _starpulse_board.Rules:
    """The crate's rules for `guards` tables (`{on, condition, reason, skill, unless_actor}`) and the merge `holds` they
    read, a ValueError for one it cannot read."""
    bindings = [
        {
            **write_hooks(guard["on"]),
            "condition": guard["condition"],
            "refuse": {key: guard[key] for key in ("reason", "skill", "unless_actor") if key in guard},
        }
        for guard in guards
    ]
    held = [{"action": {"kind": "await_merge"}, "condition": json.loads(hold.condition)} for hold in holds]
    return _starpulse_board.Rules(_sent(bindings + held))


def compiled(policy: Policy | None) -> _starpulse_board.Rules:
    """The crate's rules for the board's stored `board-rules` policy and merge holds, none with no policy."""
    return compiled_guards([]) if policy is None else compiled_guards(guards_of(policy), policy.holds)


def awaits_merge(rules: _starpulse_board.Rules, record: Mapping[str, Any]) -> bool:
    """Whether a policy in `rules` holds the task of `record` from done until its work merges."""
    return rules.awaits_merge(_sent(dict(record)))


def unruled() -> _starpulse_board.Rules:
    return _starpulse_board.Rules("[]")


class _Reads:
    """What a rule reads beyond the write, in the forms the crate takes."""

    def __init__(self, judge: Judge, *, created: bool = False) -> None:
        self._judge = judge
        self._created = created

    def state_of(self, task: str) -> str | None:
        return self._judge.state_of(task)

    def archived(self, task: str) -> bool:
        return self._judge.archived(task)

    def holders(self, name: str, value: str) -> list[str]:
        return list(self._judge.holders(name, value))

    def listed(self, field: str) -> list[str]:
        return self._judge.listed(field)

    def kind_of(self, task: str) -> str | None:
        return self._judge.kind_of(task)

    def dependencies_of(self, ids: list[str]) -> dict[str, list[str]]:
        return {task: list(held) for task, held in self._judge.dependencies_of(ids).items()}

    def linked(self, uuid: str) -> list[tuple[str, str, int]]:
        return [] if self._created else list(self._judge.linked(uuid))  # a created task has linked no pull request

    def pull_of(self, repo: str, number: int) -> str | None:
        return None if (pull := self._judge.pull_of(repo, number)) is None else _sent(dict(pull))

    def result_of(self, uuid: str, repo: str, number: int, name: str) -> str | None:
        if self._judge.result_of is not None:
            return self._judge.result_of(uuid, repo, number, name)
        pull = self._judge.pull_of(repo, number)
        return None if pull is None else pull.get("results", {}).get(name)

    def trail_of(self, machine: str, task: str) -> str:
        return _sent([dict(step) for step in self._judge.trail_of(machine, task)])


@dataclass(frozen=True)
class Judge:
    """The board a write is judged over: its `rules`, what they read and what it declares."""

    #: The rules in force, read once per judgement so a policy written meanwhile governs the next one.
    rules: Callable[[], _starpulse_board.Rules] = unruled
    #: The state of another task (a dependency a rule reads), or None when the board has none.
    state_of: Callable[[str], str | None] = lambda _: None
    archived: Callable[[str], bool] = lambda _: False
    #: The verdict record of the pull request of `(repository, number)`, or None when the board has none.
    pull_of: Callable[[str, int], Mapping[str, Any] | None] = lambda _repo, _number: None
    #: The verdict that counts of a result by `(task UUID, repository, number, name)`; None reads the `results` by name
    #: of the `pull_of` record, which a caller that states its pull requests gives.
    result_of: Callable[[str, str, int, str], str | None] | None = None
    #: Every step a machine recorded for a task, none when it recorded none.
    trail_of: Callable[[str, str], Sequence[Mapping[str, Any]]] = lambda _machine, _task: ()
    #: The keys of the owner's list a task's `kind` or `type` takes; none accepts any.
    listed: Callable[[str], list[str]] = lambda _field: []
    #: The Waiting, attention, Done and final lane ids and the Ready status.
    waiting: str | None = None
    attention: str | None = None
    done: str | None = None
    final_lane: str | None = None
    ready: str = ""
    #: The key of the state each name spells, and the status each state key is spelled as.
    names: Mapping[str, str] = field(default_factory=dict)
    statuses: Mapping[str, str] = field(default_factory=dict)
    #: The kind of an open task, None once it has ended.
    kind_of: Callable[[str], str | None] = lambda _task: None
    #: The ids of the open tasks whose field holds a value.
    holders: Callable[[str, str], list[str]] = lambda _field, _value: []
    dependencies_of: Callable[[Collection[str]], Mapping[str, Sequence[str]]] = lambda _ids: {}
    #: The board's `default_profiles`.
    matrix: Cells = field(default_factory=dict)
    #: The pull requests a task of a UUID has links to, none when the board has no store.
    linked: Callable[[str], Sequence[tuple[str, str, int]]] = lambda _uuid: ()
    effects: tuple[Effect, ...] = ()
    #: The actors a lane rule they break warns instead of refusing (`warn_actors`).
    warn_actors: frozenset[str] = frozenset()

    def config(self, *, audit: bool = False, leaving: bool = False) -> dict[str, Any]:
        """The board's lanes, statuses and declarations as the crate's and the writer's `Config` takes them."""
        return {
            "names": dict(self.names),
            "statuses": dict(self.statuses),
            "done": self.done,
            "final_lane": self.final_lane,
            "attention": self.attention,
            "waiting": self.waiting,
            "ready": self.ready,
            "entry": [effect._asdict() for effect in self.effects],
            "matrix": self.matrix,
            "render_approval": render_approval_of(self.matrix),
            "warn_actors": sorted(self.warn_actors),
        } | {name: True for name, on in (("audit", audit), ("leaving", leaving)) if on}

    def entered(
        self, front: Mapping[str, Any], earlier: Mapping[str, Any] | None, criteria: Sequence[str] | None = None
    ) -> Mapping[str, Any]:
        """`front` once the effects of the lane it enters have run, whichever writer made the move."""
        if not self.effects:
            return front
        filled = json.loads(
            _starpulse_board.entered(
                _sent(self.config()),
                _sent(dict(front)),
                None if earlier is None else _sent(dict(earlier)),
                None if criteria is None else list(criteria),
            )
        )
        # only the effects' fields are taken: the rest of `front` keeps the types its caller gave it
        changed = {
            effect.field: filled[effect.field]
            for effect in self.effects
            if effect.field in filled and filled[effect.field] != front.get(effect.field)
        }
        return {**front, **changed} if changed else front

    def standings(
        self, front: Mapping[str, Any], body: str, lanes: Collection[str]
    ) -> dict[str, dict[str, Any] | None]:
        """For each of `lanes`, the move update of the board rule that refuses moving the task there, or None when none
        does: the verdict an actor no rule exempts meets, with that of each exempt or warned actor that differs."""
        found = self.rules().standings(_sent(self.config()), _Reads(self), _sent(dict(front)), body, list(lanes))
        return json.loads(found)

    def standing(self, front: Mapping[str, Any], body: str, lane: str) -> dict[str, Any] | None:
        """`standings` of the one `lane`."""
        return self.standings(front, body, [lane])[lane]

    def frozen_refusal(self, earlier: Mapping[str, Any] | None, front: Mapping[str, Any], actor: str) -> str | None:
        """Why a freeze refuses the write of `front` over the `earlier` front matter, or None."""
        return _starpulse_board.frozen_refusal(
            None if earlier is None else _sent(dict(earlier)), _sent(dict(front)), actor
        )

    def verdict(
        self,
        earlier: tuple[Mapping[str, Any], str] | None,
        front: Mapping[str, Any],
        body: str,
        actor: str,
        *,
        audit: bool = False,
        leaving: bool = False,
        ruleless: bool = False,
        typed: Mapping[str, Any] = MappingProxyType({}),
    ) -> Written:
        """The verdict on the write of `front` and `body` over `earlier` (front matter and body, None for a create) by
        `actor`. An `audit` judges the task actor by the rules too, `leaving` skips those of a task staying in its lane,
        and a `ruleless` write meets none."""
        rules = unruled() if ruleless else self.rules()
        found = json.loads(
            rules.judge(
                _sent(self.config(audit=audit, leaving=leaving)),
                _Reads(self, created=earlier is None),
                None if earlier is None else (_sent(dict(earlier[0])), earlier[1]),
                _sent(dict(front)),
                body,
                _sent(dict(typed)),
                actor,
            )
        )
        if found["ok"]:
            return Written(True, warnings=tuple(found["warnings"]))
        return Written(False, found["message"], found["skill"], lint=bool(found["rule"]), rule=found["rule"])
