"""The `[scheduler]` config block: the policy the scheduler loop runs under, every key optional.

With no block the scheduler has everything it needs: the board's initial lane is the eligible lane and the four
capacity dimensions have the limits below. `lane`, `review_lane` and `[scheduler.limits]` each override one default; a
key left out keeps its default. A lane setting names a role the board's machine declares, or a lane's id.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, fields
from functools import partial
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any

from starpulse.contracts.values.spelling import spelled
from starpulse.contracts.values.store_values import Dimension, LimitSource
from starpulse.contracts.values.task_values import Rating

if TYPE_CHECKING:
    from starpulse.machine_engine.model.state_roles import StateRoles

__all__ = ["LEVELS", "Scheduler", "SchedulerError", "parse_scheduler", "served"]

#: A Task's Impact and Urgency levels, lowest first.
LEVELS = (Rating.LOW, Rating.MEDIUM, Rating.HIGH)

#: The Priority matrix: the weight of each `<impact>/<urgency>` cell (the product of the two levels' places, 1 to 3),
#: and `default`, the weight of a Task that carries neither, which is the middle cell's.
_MATRIX = {f"{i}/{u}": float((a + 1) * (b + 1)) for a, i in enumerate(LEVELS) for b, u in enumerate(LEVELS)} | {
    "default": 4.0
}

_KEYS = {"lane", "review_lane", "limits", "cpu_excluded_groups"}


#: The actor of the scheduler's own moves: a board machine may name it as a writer on any server, as the scheduler is built in.
ACTOR = "starpulse/scheduler"


class SchedulerError(ValueError):
    """The block cannot be run from; the message names the key to fix."""


def served(config_limit: float, override: float | None) -> dict[str, object]:
    """The limit in force, where it comes from and what the config would give it, as the status serves one dimension."""
    return {
        "limit": float(config_limit if override is None else override),
        "source": LimitSource.CONFIG if override is None else LimitSource.ADMIN,
        "configLimit": float(config_limit),
    }


@dataclass(frozen=True)
class Scheduler:
    lane: str | None = None
    """The role whose lane's tasks are eligible, or that lane's id; none: the board's initial lane."""
    review_lane: str | None = None
    """The role, or lane id, whose tasks' points are the review load; none: the board's lane that waits on a pull request."""
    limits: Mapping[str, float] = field(
        default_factory=partial(
            dict, {Dimension.CPU: 80, Dimension.MEMORY: 80, Dimension.SESSIONS: 2, Dimension.REVIEW: 20}
        )
    )
    """Each dimension's limit: CPU and memory in percent, sessions as a count, review in points."""
    cpu_excluded_groups: tuple[str, ...] = ()
    """The control groups whose use the host CPU reading leaves out, as paths under `/sys/fs/cgroup`."""

    def with_overrides(
        self,
        session_override: Callable[[str], int | None],
        limit_override: Callable[[str], float | None] = lambda name: None,
    ) -> Scheduler:
        """This policy with `session_override` consulted before the configured session limits and `limit_override`
        before the configured cpu and memory limits."""
        return _Overridden(
            **{f.name: getattr(self, f.name) for f in fields(self)},
            session_override=session_override,
            limit_override=limit_override,
        )

    def override_of(self, harness: str) -> int | None:
        """The session cap an operator set in Admin for `harness`; none here, the policy `with_overrides` returns has them."""
        return None

    def limit_override_of(self, name: str) -> float | None:
        """The cpu or memory limit an operator set in Admin; none here, the policy `with_overrides` returns has them."""
        return None

    def limit(self, name: str) -> float:
        """The limit on dimension `name`: the Admin override when one is set, else the configured limit."""
        override = self.limit_override_of(name)
        return float(override) if override is not None else float(self.limits[name])

    def effective_limits(self) -> dict[str, float]:
        """Every dimension's limit as it stands now, the Admin cpu and memory overrides applied."""
        return {name: self.limit(name) for name in self.limits}

    def capacity_limit(self, name: str) -> dict[str, Any]:
        """The cpu or memory limit in force, where it comes from and what the config would give it, as the status serves it."""
        return served(float(self.limits[name]), self.limit_override_of(name))

    def eligible_lane(self, initial: str, roles: StateRoles) -> str:
        """The lane scheduler admits from: the one the configured role names, else the board's `initial` lane."""
        return roles.carrying(self.lane) if self.lane else initial

    def reviewed_lane(self, roles: StateRoles) -> str | None:
        """The lane whose points are the review load: the one the configured role names, else the board's `review` lane."""
        return roles.carrying(self.review_lane) if self.review_lane else roles.review

    def priority_of(self, task: Mapping[str, Any]) -> tuple[str, float]:
        """The task's Priority cell (`default` without both Impact and Urgency) and the weight the matrix gives it."""
        cell = f"{task.get('impact')}/{task.get('urgency')}"
        cell = cell if cell in _MATRIX else "default"
        return cell, _MATRIX[cell]

    def configured_session_limit(self) -> float:
        """The `starpulse.toml` session cap, the same for every harness."""
        return float(self.limits[Dimension.SESSIONS])

    def session_limit(self, harness: str) -> float:
        """The session cap for `harness`: the Admin override when one is set, else the configured limit."""
        override = self.override_of(harness)
        return float(override) if override is not None else self.configured_session_limit()

    def session_cap(self, harness: str) -> dict[str, Any]:
        """The cap `harness` runs under, where it comes from and what the config would give it, as the status serves it."""
        override = self.override_of(harness)
        return {
            "harness": harness,
            "limit": self.session_limit(harness),
            "source": LimitSource.CONFIG if override is None else LimitSource.ADMIN,
            "configLimit": self.configured_session_limit(),
        }


@dataclass(frozen=True)
class _Overridden(Scheduler):
    """The policy with the Admin session caps beside it; a subclass so the config's own fields, which `config check` and
    the reference list, stay the `starpulse.toml` keys."""

    session_override: Callable[[str], int | None] = field(default=lambda harness: None, compare=False, repr=False)
    """Read on every call, so a change takes effect on the loop's next pass."""
    limit_override: Callable[[str], float | None] = field(default=lambda name: None, compare=False, repr=False)
    """Read on every call, so a changed cpu or memory limit takes effect on the sampler's next reading."""

    def override_of(self, harness: str) -> int | None:
        return self.session_override(harness)

    def limit_override_of(self, name: str) -> float | None:
        return self.limit_override(name)


def _lane(value: object, key: str) -> str | None:
    if value is not None and not (isinstance(value, str) and value):
        raise SchedulerError(f"scheduler {key} must name a role or a lane")
    return value


def _number(value: object, key: str) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float) or value <= 0:
        raise SchedulerError(f"scheduler {key} must be a number above zero")
    return value


def _limits(raw: object, known: Mapping[str, float]) -> dict[str, float]:
    """The numbers of `[scheduler.limits]`; a dimension outside `known` is refused."""
    if not isinstance(raw, dict):
        raise SchedulerError("scheduler limits must be an [scheduler.limits] table")
    raw = {spelled(name, known): value for name, value in raw.items()}
    if unknown := sorted(raw.keys() - known.keys()):
        raise SchedulerError(f"scheduler limits: unknown {', '.join(unknown)}; known: {', '.join(known)}")
    return {name: _number(value, name) for name, value in raw.items()}


def _groups(raw: object) -> tuple[str, ...]:
    """The control-group paths of `cpu_excluded_groups`, without outer slashes; one inside another would count twice."""
    if not isinstance(raw, list) or not all(isinstance(group, str) for group in raw):
        raise SchedulerError("scheduler cpu_excluded_groups must be a list of control-group paths")
    paths = [PurePosixPath(group.strip("/")) for group in raw]
    for at, path in enumerate(paths):
        if not path.parts or ".." in path.parts or path.is_relative_to("sys/fs/cgroup"):
            raise SchedulerError(f"scheduler cpu_excluded_groups: {raw[at]!r} must be a path below /sys/fs/cgroup")
        if any(path.is_relative_to(other) for other in paths[:at] + paths[at + 1 :]):
            raise SchedulerError(f"scheduler cpu_excluded_groups: {raw[at]!r} is listed twice or inside another")
    return tuple(map(str, paths))


def parse_scheduler(raw: object) -> Scheduler:
    """The `[scheduler]` table a config has, as policy; a config without one takes `Scheduler()` instead. Each refusal names the key to fix."""
    if not isinstance(raw, dict):
        raise SchedulerError("scheduler must be an [scheduler] table")
    if unknown := sorted(raw.keys() - _KEYS):
        raise SchedulerError(f"unknown scheduler key(s) {', '.join(unknown)}; known: {', '.join(sorted(_KEYS))}")
    defaults = Scheduler()
    lane, review_lane = _lane(raw.get("lane"), "lane"), _lane(raw.get("review_lane"), "review_lane")
    limits = _limits(raw.get("limits", {}), defaults.limits)
    groups = _groups(raw.get("cpu_excluded_groups", []))
    return Scheduler(lane, review_lane, {**defaults.limits, **limits}, groups)
