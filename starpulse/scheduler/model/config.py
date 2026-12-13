"""The `[scheduler]` config block: the policy the scheduler loop runs under, every key optional.

With no block the scheduler has everything it needs: the board's initial lane is the eligible lane, the built-in
tier weights price a task by its tier, an unsized task counts as `unsized_points`, and the four capacity
dimensions have the limits below. `lane`, `review_lane`, `unsized_points`, `state_dir`, `[scheduler.tier_weights]`,
`[scheduler.priority_matrix]` and `[scheduler.limits]` each override one default; a key left out keeps its default.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, fields
from functools import partial
from typing import Any

__all__ = ["DIMENSIONS", "LEVELS", "Scheduler", "SchedulerError", "parse_scheduler", "served"]

#: The capacity dimensions: host CPU and memory (percent), scheduler sessions in flight, and review-lane points.
DIMENSIONS = ("cpu", "memory", "sessions", "review")

#: A Task's Impact and Urgency levels, lowest first.
LEVELS = ("low", "medium", "high")

#: The Priority matrix: the weight of each `<impact>/<urgency>` cell (the product of the two levels' places, 1 to 3),
#: and `default`, the weight of a Task that carries neither, which is the middle cell's.
_MATRIX = {f"{i}/{u}": float((a + 1) * (b + 1)) for a, i in enumerate(LEVELS) for b, u in enumerate(LEVELS)} | {
    "default": 4.0
}

_KEYS = {
    "lane",
    "review_lane",
    "unsized_points",
    "state_dir",
    "tier_weights",
    "priority_matrix",
    "limits",
    "session_limits",
    "verify_lane",
    "verify_model",
    "verify_effort",
}


#: The actor of the scheduler's own moves: a board machine may name it as a writer on any server, as the scheduler is built in.
ACTOR = "starpulse/scheduler"


class SchedulerError(ValueError):
    """The block cannot be run from; the message names the key to fix."""


def served(config_limit: float, override: float | None) -> dict[str, object]:
    """The limit in force, where it comes from and what the config would give it, as the status serves one dimension."""
    return {
        "limit": float(config_limit if override is None else override),
        "source": "starpulse.toml" if override is None else "admin",
        "configLimit": float(config_limit),
    }


@dataclass(frozen=True)
class Scheduler:
    lane: str | None = None
    """The lane whose tasks are eligible; none: the board's initial lane."""
    review_lane: str | None = None
    """The lane whose tasks' points are the review load; none: the board's lane that waits on a pull request."""
    unsized_points: int = 3
    """The points a task with no `size` field counts as."""
    state_dir: str | None = None
    """Where the file the switch was kept in before the store are imported from, relative to the config's directory; none: beside the config."""
    tier_weights: Mapping[str, float] = field(default_factory=partial(dict, standard=2, deep=4))
    """What a point costs on each agent tier: a task's demand starts from its points times its tier's weight."""
    priority_matrix: Mapping[str, float] = field(default_factory=partial(dict, _MATRIX))
    """The Priority weight of each `<impact>/<urgency>` cell, and `default` for a Task with no Impact or Urgency."""
    limits: Mapping[str, float] = field(default_factory=partial(dict, cpu=80, memory=80, sessions=2, review=20))
    """Each dimension's limit: CPU and memory in percent, sessions as a count, review in points."""
    session_limits: Mapping[str, float] = field(default_factory=dict)
    """Per-harness session caps; a harness left out uses `limits["sessions"]`."""
    verify_lane: str | None = None
    """The lane whose tasks get a `Verify TASK-N` session on `verify_model` at `verify_effort`, admitted once the eligible lane has none; none: no verify lane."""
    verify_model: str | None = None
    verify_effort: str | None = None
    """The effort of every verify session; `verify_model` alone is set together with `verify_lane`."""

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

    def eligible_lane(self, initial: str) -> str:
        """The lane scheduler admits from: the configured one, else the board's `initial` lane."""
        return self.lane or initial

    def reviewed_lane(self, review: str | None) -> str | None:
        """The lane whose points are the review load: the configured one, else the board's `review` lane."""
        return self.review_lane or review

    def priority_of(self, task: Mapping[str, Any]) -> tuple[str, float]:
        """The task's Priority cell (`default` without both Impact and Urgency) and the weight the matrix gives it."""
        cell = f"{task.get('impact')}/{task.get('urgency')}"
        cell = cell if cell in self.priority_matrix else "default"
        return cell, float(self.priority_matrix[cell])

    def configured_session_limit(self, harness: str) -> float:
        """The `starpulse.toml` session cap for `harness`: its own when set, else the shared `sessions` limit."""
        return float(self.session_limits.get(harness, self.limits["sessions"]))

    def session_limit(self, harness: str) -> float:
        """The session cap for `harness`: the Admin override when one is set, else the configured limit."""
        override = self.override_of(harness)
        return float(override) if override is not None else self.configured_session_limit(harness)

    def session_cap(self, harness: str) -> dict[str, Any]:
        """The cap `harness` runs under, where it comes from and what the config would give it, as the status serves it."""
        override = self.override_of(harness)
        return {
            "harness": harness,
            "limit": self.session_limit(harness),
            "source": "starpulse.toml" if override is None else "admin",
            "configLimit": self.configured_session_limit(harness),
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
        raise SchedulerError(f"scheduler {key} must be the id of a lane")
    return value


def _number(value: object, key: str) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float) or value <= 0:
        raise SchedulerError(f"scheduler {key} must be a number above zero")
    return value


def _table(raw: object, key: str, known: Mapping[str, float] | None) -> dict[str, float]:
    """The numbers of `[scheduler.<key>]`; with `known`, a name outside it is refused."""
    if not isinstance(raw, dict):
        raise SchedulerError(f"scheduler {key} must be an [scheduler.{key}] table")
    if known is not None and (unknown := sorted(raw.keys() - known.keys())):
        raise SchedulerError(f"scheduler {key}: unknown {', '.join(unknown)}; known: {', '.join(known)}")
    return {name: _number(value, name) for name, value in raw.items()}


def parse_scheduler(raw: object) -> Scheduler:
    """The `[scheduler]` table a config has, as policy; a config without one takes `Scheduler()` instead. Each refusal names the key to fix."""
    if not isinstance(raw, dict):
        raise SchedulerError("scheduler must be an [scheduler] table")
    if unknown := sorted(raw.keys() - _KEYS):
        raise SchedulerError(f"unknown scheduler key(s) {', '.join(unknown)}; known: {', '.join(sorted(_KEYS))}")
    defaults = Scheduler()
    lane, review_lane = _lane(raw.get("lane"), "lane"), _lane(raw.get("review_lane"), "review_lane")
    unsized = raw.get("unsized_points", defaults.unsized_points)
    if isinstance(unsized, bool) or not isinstance(unsized, int) or unsized < 1:
        raise SchedulerError("scheduler unsized_points must be a whole number of 1 or more")
    state_dir = raw.get("state_dir")
    if state_dir is not None and not (isinstance(state_dir, str) and state_dir):
        raise SchedulerError("scheduler state_dir must be a directory path")
    weights = _table(raw.get("tier_weights", {}), "tier_weights", None)
    matrix = _table(raw.get("priority_matrix", {}), "priority_matrix", defaults.priority_matrix)
    limits = _table(raw.get("limits", {}), "limits", defaults.limits)
    session_limits = _table(raw.get("session_limits", {}), "session_limits", None)
    verify_lane, verify_model, verify_effort = (raw.get(f"verify_{key}") for key in ("lane", "model", "effort"))
    if (verify_lane is None) != (verify_model is None):
        missing = "verify_model" if verify_model is None else "verify_lane"
        raise SchedulerError(f"scheduler {missing} must be set with its verify_lane or verify_model pair")
    _lane(verify_lane, "verify_lane")
    # the verify lane is exempt from the incident hold, so ordinary admission must be another lane, known at load
    if verify_lane is not None and lane in (None, verify_lane):
        raise SchedulerError("scheduler verify_lane needs a scheduler lane that differs from it")
    for key, value in (("verify_model", verify_model), ("verify_effort", verify_effort)):
        if value is not None and not (isinstance(value, str) and value):
            raise SchedulerError(f"scheduler {key} must name what a verify session starts on")
    return Scheduler(
        lane,
        review_lane,
        unsized,
        state_dir,
        {**defaults.tier_weights, **weights},
        {**defaults.priority_matrix, **matrix},
        {**defaults.limits, **limits},
        session_limits,
        verify_lane,
        verify_model,
        verify_effort,
    )
