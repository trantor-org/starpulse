"""Admission: whether a Ready task fits the capacity left, and in what order the tasks that fit go.

A task's demand is priced by what a task of its tier and size has drawn. A `BLOCKER` task goes first and holds the room
it needs from every other Ready task, so it takes the next room that frees, never past a limit. The tasks that fit go in
the order of the task's `tier` field's position in `TIERS`, then the heaviest Priority weight, the most open tasks waiting
on it directly, the deepest critical path and the id; nothing but the field picks a task's tier, and no dependents lift
crosses tiers. A task in a `LEFTOVER_TIERS` tier (`decide`) ranks after every other task and is priced against the
headroom less the demand of every other task admitted, so it takes only the room the others leave. Its session frames the
choice and parks for the operator.

The rule is pure over the sampler's readings, the policy, the run ledger and the board's tasks; the loop that acts on it
is not here. It reads the headroom it is given, so a caller that starts a task passes the readings
again, with that task's demand in them, before deciding the next.
"""

import logging
import re
from collections.abc import Collection, Mapping
from dataclasses import dataclass, replace
from types import MappingProxyType
from typing import Any

from starpulse.contracts.tiers import DEFAULT_TIER, LEFTOVER_TIERS, TIERS
from starpulse.event_log.incident_scope import INCIDENT_LABEL, dependency_closure, holds
from starpulse.scheduler.model.config import DIMENSIONS, Scheduler
from starpulse.scheduler.model.inputs import points
from starpulse.scheduler.model.ledger import Ledger
from starpulse.scheduler.model.sampler import Reading

#: Runs of one tier and size it takes before their measured demand replaces the prior.
MIN_RUNS = 3
#: Percent of CPU and of memory one point at tier weight 1 is priced at, until runs measure it.
PERCENT_PER_UNIT = 1.0
#: Why a task whose profile names no tier the policy weighs is refused: a session needs a profile to run on.
NO_PROFILE = "no agent profile"
#: The refusal of a frozen task: no session starts for it until it is unfrozen, whatever room is left.
FROZEN = "frozen"
#: The gate a task meets when an open incident holds it; its decision is `blocked_by` the incident's owner task.
INCIDENT = INCIDENT_LABEL

#: The label a post-merge QA miss puts on the task it sends back to In Progress: its fix goes before any other work.
REGRESSION = "regression"
#: The label a bug blocking deploys, the board or the scheduler carries: it is admitted before any other Ready task.
BLOCKER = "blocker"

#: The dimensions in the order they refuse: full session slots first, so a new session refused for cpu had a free slot.
_REFUSAL_ORDER = tuple(sorted(DIMENSIONS, key=lambda name: name != "sessions"))

#: The gates a task meets in the order `decide` tries them, named as the `gate` label of the admission metric.
GATES = (FROZEN, INCIDENT, "profile", *_REFUSAL_ORDER)

logger = logging.getLogger(__name__)

_TIER = re.compile(r"@agent-([a-z]+)-")


def tier_of(task: Mapping[str, Any]) -> str:
    """The tier of the task's agent profile (`@agent-standard-high` is `standard`); empty for a profile with none."""
    match = _TIER.match(task["model"] or "")
    return match[1] if match else ""


def demand(
    task: Mapping[str, Any],
    policy: Scheduler,
    ledger: Ledger,
    means: dict[tuple[str, int], dict[str, float] | None] | None = None,
) -> dict[str, float]:
    """What `task` draws on each dimension: the mean peak of past runs of its tier and size once `MIN_RUNS` exist, else
    its prior: its points times its tier's weight as a share of CPU and memory, one session, its points of review.

    A tier with no weight prices at the dearest, so a task of an unknown profile never fits where a known one would not.
    `means` keeps what the ledger answered per tier and size, for a caller pricing many tasks in one pass.
    """
    tier, size = tier_of(task), points(task, policy.unsized_points)
    means = {} if means is None else means
    if (tier, size) not in means:
        means[tier, size] = ledger.measured(tier, size, MIN_RUNS)
    if (measured := means[tier, size]) is not None:
        return dict(measured)
    percent = size * policy.tier_weights.get(tier, max(policy.tier_weights.values())) * PERCENT_PER_UNIT
    return {"cpu": percent, "memory": percent, "sessions": 1, "review": size}


@dataclass(frozen=True)
class Decision:
    """One eligible task's verdict.

    It is `admitted` when its `demand` fits every dimension's headroom, else `blocked_by` the first dimension it overfits, sessions before the rest;
    `overfit` lists every one it overfits, in gate order, empty for a task refused `NO_PROFILE`.
    `depth` is the longest chain of open tasks waiting on it; `priority` the Priority matrix cell the task ranked by
    (`<impact>/<urgency>`, or `default` for a task with neither) and `weight` that cell's Priority weight.
    `enforced_rank` numbers the admitted tasks from 1 by the order admission follows.
    """

    task: str
    admitted: bool
    blocked_by: str | None
    demand: Mapping[str, float]
    depth: int
    priority: str = "default"
    weight: float = 1.0
    enforced_rank: int | None = None
    overfit: tuple[str, ...] = ()


def gate_verdicts(decision: Decision) -> list[tuple[str, str]]:
    """Each gate `decision` met and what it said: `admitted` for a gate it passed, `refused` for the one that bound.

    The gates are tried in order and the first that binds refuses: the freeze, an open incident, a missing profile or a dimension the task overfits, so a refused task never met the gates after it.
    """
    binding = decision.blocked_by
    if binding == NO_PROFILE:
        binding = "profile"
    elif binding not in GATES and binding is not None:
        binding = INCIDENT  # the owner task that holds it
    verdicts = []
    for gate in GATES:
        if gate == binding:
            return [*verdicts, (gate, "refused")]
        verdicts.append((gate, "admitted"))
    return verdicts


def needs_operator(task: Mapping[str, Any]) -> bool:
    """Whether `task` asks the operator for a decision, which a session can only frame and park."""
    return task.get("kind") == "decide"


def _leftover(task: Mapping[str, Any]) -> bool:
    """Whether `task`'s tier is a leftover one, so it goes last and takes only the room others leave."""
    return task.get("tier") in LEFTOVER_TIERS


def _blocker(task: Mapping[str, Any]) -> bool:
    """Whether `task` carries the `BLOCKER` label, so it ranks first and holds its room from other Ready work."""
    return BLOCKER in task["labels"]


def _dependents(tasks: Collection[Mapping[str, Any]]) -> dict[str, int]:
    """How many open tasks wait on each task directly."""
    counts: dict[str, int] = {}
    for task in tasks:
        for dependency in task["dependencies"]:
            counts[dependency] = counts.get(dependency, 0) + 1
    return counts


def _enforced_key(
    task: Mapping[str, Any], dependents: int, decision: Decision, started: float | None
) -> tuple[Any, ...]:
    """Where `task` goes in the enforced order: a task with a start time first, oldest first; then a blocker; then
    a leftover tier last, else its `tier` field's position in `TIERS` (a task with none or an unknown one takes the
    default tier), then the heaviest weight, dependents, depth and id."""
    tier = task.get("tier")
    return (
        started is None,
        started or 0.0,
        not _blocker(task),
        _leftover(task),
        TIERS.index(tier if tier in TIERS else DEFAULT_TIER),
        -decision.weight,
        -dependents,
        -decision.depth,
        decision.task,
    )


def _depths(tasks: Collection[Mapping[str, Any]]) -> dict[str, int]:
    """Each task's critical-path depth: itself plus the longest chain of open tasks that wait on it, directly or not."""
    dependents: dict[str, list[str]] = {}
    for task in tasks:
        for dependency in task["dependencies"]:
            dependents.setdefault(dependency, []).append(task["id"])
    depths: dict[str, int] = {}

    def depth(task_id: str, above: frozenset[str]) -> int:
        if task_id not in depths:
            if waiting := dependents.get(task_id):
                above = above | {task_id}  # a dependency cycle ends the chain rather than the recursion
                depths[task_id] = 1 + max((depth(after, above) for after in waiting if after not in above), default=0)
            else:
                depths[task_id] = 1
        return depths[task_id]

    return {task["id"]: depth(task["id"], frozenset()) for task in tasks}


def _why(blocked_by: str | None) -> str:
    """The refusal a log line gives: the dimension that is full, the missing profile, the freeze or the incident's owner."""
    if blocked_by in (NO_PROFILE, FROZEN):
        return blocked_by
    return f"{blocked_by} full" if blocked_by in DIMENSIONS else f"held by incident {blocked_by}"


def _held_by(
    task: Mapping[str, Any], incidents: Collection[Mapping[str, Any]], dependencies: Mapping[str, Any]
) -> str | None:
    """The owner of the first open incident that holds `task`, else None."""
    return next(
        (
            owner["id"]
            for owner in incidents
            if holds(
                owner, owner["incident"], task, dependency_closure(owner["id"], lambda name: dependencies.get(name, ()))
            )
        ),
        None,
    )


def holding(
    tasks: Collection[Mapping[str, Any]], lane: str, incidents: Collection[Mapping[str, Any]]
) -> list[Mapping[str, Any]]:
    """The owners of `incidents` that hold at least one workable, unfrozen task of `lane`."""
    ready = [task for task in tasks if task["state"] == lane and task["workable"] and not task.get("frozen")]
    dependencies = {task["id"]: task["dependencies"] for task in tasks}
    return [owner for owner in incidents if any(_held_by(task, [owner], dependencies) for task in ready)]


def decide(
    tasks: Collection[Mapping[str, Any]],
    lane: str,
    readings: Collection[Reading],
    policy: Scheduler,
    ledger: Ledger,
    *,
    log: bool = True,
    starting: Mapping[str, float] = MappingProxyType({}),
    entering: Collection[str] = (),
    refusals_logged: dict[str, str | None] | None = None,
    incidents: Collection[Mapping[str, Any]] = (),
) -> list[Decision]:
    """A decision for each workable task of `tasks` in `lane`, the admitted first in enforced order, then the refused.

    The refused follow in that order too, so the first decision is the task that would start first.

    A frozen task is refused `FROZEN` and holds no room. A task an open incident holds
    (`incidents` are the owner tasks, each carrying its scope as `incident`) is refused with its owner as `blocked_by`
    and holds no room; the owner and the tasks it depends on stay admissible, and a verify-lane pass holds none. A task whose profile names no tier in the policy's weights is
    refused `NO_PROFILE`, whatever room is left. A blocker is decided first, and every other task but a `starting` one is priced against the headroom less the demand of every
    blocker that has a profile and fits under every limit, admitted or not, so ordinary work never takes the room a
    waiting blocker needs, and a blocker no room can ever fit holds none. A
    leftover-tier task is priced against the headroom less the demand of every other task admitted, so it starts only
    when nothing else needs the room, and ranks after them.

    `tasks` are all the open tasks, because a task's depth counts the ones waiting on it in other lanes. Each decision is
    logged unless `log` is off, as for a read that only looks. A refusal is logged once while its cause lasts:
    `refusals_logged`, kept by the caller across passes, maps each task already logged to its cause and is trimmed to the
    ones still refused, so a task that is admitted and refused again, or refused for another cause, logs again.

    A task of `starting` (a resume or a nudge the task actor wants sent, with the time it asked) is decided whatever its
    lane: it draws no session (it holds its slot already, or is in Needs attention, which holds none), and the room it
    needs is the rest of its demand. A dimension a task draws none of never refuses it, so held sessions over the cap
    never keep an idle holder from being woken to free its slot. It ranks ahead of Ready work, first come first served by that time. A task of `entering` is
    a `starting` one outside In Progress that an automatic move would put there: it holds no slot yet, so it draws its
    session.
    """
    depths, dependents = _depths(tasks), _dependents(tasks)
    dependencies = {task["id"]: task["dependencies"] for task in tasks}
    headroom = {reading.name: reading.limit - reading.use for reading in readings}
    limits = {reading.name: reading.limit for reading in readings}
    decisions, keys = [], {}
    reserved = dict.fromkeys(DIMENSIONS, 0.0)
    held = dict.fromkeys(DIMENSIONS, 0.0)  # what the blockers need, kept from every other Ready task
    workable = [task for task in tasks if task["workable"] and (task["state"] == lane or task["id"] in starting)]
    means: dict[tuple[str, int], dict[str, float] | None] = {}

    # the blockers first, so the room they hold is known; the decisions last, after the room the others take is known
    for task in sorted(workable, key=lambda task: (not _blocker(task), _leftover(task))):
        need = demand(task, policy, ledger, means)
        first = _blocker(task) and task["id"] not in starting
        if task["id"] in starting and task["id"] not in entering:
            need = {**need, "sessions": 0}
        room = {
            name: headroom[name]
            - (0 if first or task["id"] in starting else held[name])
            - (reserved[name] if _leftover(task) else 0)
            for name in DIMENSIONS
        }
        overfit = tuple(name for name in _REFUSAL_ORDER if need[name] and need[name] > room[name])
        if task.get("frozen"):
            blocked_by: str | None = FROZEN
            overfit = ()
        elif (
            task["id"] not in starting
            and lane != policy.verify_lane
            and (owner := _held_by(task, incidents, dependencies))
        ):
            blocked_by = owner
            overfit = ()
        elif tier_of(task) not in policy.tier_weights:
            blocked_by = NO_PROFILE
            overfit = ()
        else:
            blocked_by = overfit[0] if overfit else None
        if (
            first
            and (blocked_by is None or blocked_by in DIMENSIONS)
            and all(need[name] <= limits[name] for name in DIMENSIONS)
        ):
            held = {name: held[name] + need[name] for name in DIMENSIONS}
        elif blocked_by is None and not _leftover(task):
            reserved = {name: reserved[name] + need[name] for name in DIMENSIONS}
        priority, weight = policy.priority_of(task)
        decision = Decision(
            task["id"], blocked_by is None, blocked_by, need, depths[task["id"]], priority, weight, overfit=overfit
        )
        keys[decision.task] = _enforced_key(
            task, dependents.get(decision.task, 0), decision, starting.get(decision.task)
        )
        decisions.append(decision)
    admitted = [d for d in decisions if d.admitted]
    enforced = sorted(admitted, key=lambda d: keys[d.task])
    ranked = [replace(d, enforced_rank=rank) for rank, d in enumerate(enforced, 1)]
    refused = sorted((d for d in decisions if not d.admitted), key=lambda d: keys[d.task])
    if refusals_logged is not None and log:
        refused_logged = [d for d in refused if refusals_logged.get(d.task) != d.blocked_by]
        refusals_logged.clear()
        refusals_logged.update((d.task, d.blocked_by) for d in refused)
    else:
        refused_logged = refused
    for decision in [*ranked, *refused_logged] if log else ():
        logger.info(
            "StarPulse scheduler: %s %s enforced_rank=%s",
            decision.task,
            "admitted" if decision.admitted else f"refused ({_why(decision.blocked_by)})",
            decision.enforced_rank,
        )
    return [*ranked, *refused]
