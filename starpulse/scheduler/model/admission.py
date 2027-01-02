"""Admission: whether a Ready task fits the capacity left, and in what order the tasks that fit go.

A task's demand is its prior: its points times its tier's weight. A `BLOCKER` task goes first and holds the room
it needs from every other Ready task, so it takes the next room that frees, never past a limit. The tasks that fit go in
the order of the task's `derived_tier` (a `regression` label, a bug, the rest, a `decide` task), except that a task high
on both Impact and Urgency goes directly after the regressions. Then come the heaviest Priority weight, the share done
of a milestone at 90% or more, the most open tasks it holds alone (those whose unfinished dependencies lead back to it
and no other task), the deepest critical path and the id; no count lifts a task across tiers. A task in a `LEFTOVER_TIERS` tier (`decide`) ranks after every other
task and is priced against the headroom less the demand of every other task admitted, so it takes only the room the
others leave. Its session frames the choice and parks for the operator.

The rule is pure over the sampler's readings, the policy and the board's tasks; the loop that acts on it
is not here. It reads the headroom it is given, so a caller that starts a task passes the readings
again, with that task's demand in them, before deciding the next.
"""

import logging
from collections import Counter
from collections.abc import Collection, Mapping
from dataclasses import dataclass, replace
from typing import Any

from starpulse.contracts.tasks.tiers import LEFTOVER_TIERS, TIERS, Tier, derived_tier
from starpulse.contracts.values.store_values import Dimension
from starpulse.contracts.values.task_values import ModelClass, Rating, TierName
from starpulse.event_log.tasks.incident_scope import INCIDENT_LABEL, dependency_closure, holds
from starpulse.scheduler.model.config import Scheduler
from starpulse.scheduler.model.inputs import points
from starpulse.scheduler.model.sampler import Reading

#: Percent of CPU and of memory one point at tier weight 1 is priced at.
PERCENT_PER_UNIT = 1.0

#: What a point costs on each agent tier.
TIER_WEIGHTS = {ModelClass.STANDARD: 2, ModelClass.DEEP: 4}
#: Why a task whose `model` the policy does not weigh is refused: a session needs a model to run on.
NO_PROFILE = "no agent profile"
#: The refusal of a frozen task: no session starts for it until it is unfrozen, whatever room is left.
FROZEN = "frozen"
#: The gate a task meets when an open incident holds it; its decision is `blocked_by` the incident's owner task.
INCIDENT = INCIDENT_LABEL

#: The label a bug blocking deploys, the board or the scheduler carries: it is admitted before any other Ready task.
BLOCKER = "blocker"

#: The dimensions in the order they refuse: full session slots first, so a new session refused for cpu had a free slot.
_REFUSAL_ORDER = tuple(sorted(Dimension, key=lambda name: name != Dimension.SESSIONS))

#: The gates a task meets in the order `decide` tries them, named as the `gate` label of the admission metric.
GATES = (FROZEN, INCIDENT, "profile", *_REFUSAL_ORDER)

logger = logging.getLogger(__name__)


def tier_of(task: Mapping[str, Any]) -> str:
    """The tier the policy weighs the task at: its `model`, empty when it names none."""
    return task["model"] or ""


def demand(task: Mapping[str, Any], policy: Scheduler) -> dict[str, float]:
    """What `task` draws on each dimension: its points times its tier's weight as a share of CPU and memory, one
    session, its points of review.

    A tier with no weight prices at the dearest, so a task of an unknown model never fits where a known one would not.
    """
    size = points(task)
    percent = size * TIER_WEIGHTS.get(tier_of(task), max(TIER_WEIGHTS.values())) * PERCENT_PER_UNIT
    return {Dimension.CPU: percent, Dimension.MEMORY: percent, Dimension.SESSIONS: 1, Dimension.REVIEW: size}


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


def _rank(task: Mapping[str, Any]) -> Tier:
    return derived_tier(task["labels"], task.get("type") or "", task.get("kind"))


def _leftover(task: Mapping[str, Any]) -> bool:
    """Whether `task`'s tier is a leftover one, so it goes last and takes only the room others leave."""
    return _rank(task) in LEFTOVER_TIERS


def _blocker(task: Mapping[str, Any]) -> bool:
    """Whether `task` carries the `BLOCKER` label, so it ranks first and holds its room from other Ready work."""
    return BLOCKER in task["labels"]


def _high_on_both(task: Mapping[str, Any]) -> bool:
    """Whether `task`'s Impact and Urgency are both high, which places it ahead of the bug and standard tiers."""
    return task.get("impact") == task.get("urgency") == Rating.HIGH


def _held_alone(tasks: Collection[Mapping[str, Any]]) -> Counter[str]:
    """How many open tasks each root (no open dependency) holds alone: those whose walk up reaches it and no other."""
    reached: dict[str, set[str]] = {task["id"]: set() for task in tasks}
    waiting: dict[str, list[str]] = {}
    walk: list[tuple[str, str]] = []
    for task in tasks:
        unfinished = [dependency for dependency in task["dependencies"] if dependency in reached]
        for dependency in unfinished:
            waiting.setdefault(dependency, []).append(task["id"])
        if not unfinished:
            walk.append((task["id"], task["id"]))
    while walk:
        task_id, root = walk.pop()
        # Two roots already rule a task out, so it passes on no more: a cycle ends here and no walk is repeated per root.
        if len(reached[task_id]) < 2 and root not in reached[task_id]:
            reached[task_id].add(root)
            walk.extend((after, root) for after in waiting.get(task_id, ()))
    return Counter(root for task_id, roots in reached.items() if len(roots) == 1 for root in roots if root != task_id)


def _nearly_done(task: Mapping[str, Any], progress: Mapping[str, tuple[int, int]]) -> float:
    """The share of `task`'s milestone that is done when that is 90% or more, else 0."""
    done, total = progress.get(task.get("milestone") or "", (0, 0))
    return done / total if total and 10 * done >= 9 * total else 0.0


def _enforced_key(
    task: Mapping[str, Any], nearly_done: float, held_alone: int, weight: float, depth: int
) -> tuple[Any, ...]:
    """Where `task` goes in the enforced order, a lower key first: a blocker, then a leftover tier last. Of the others,
    a regression, then a task high on both Impact and Urgency; then tier, weight, its milestone's share
    (`_nearly_done`), tasks held alone, depth and id."""
    return (
        not _blocker(task),
        _leftover(task),
        _rank(task) != TierName.REGRESSION,
        not _high_on_both(task),
        TIERS.index(_rank(task)),
        -weight,
        -nearly_done,
        -held_alone,
        -depth,
        task["id"],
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


def places(
    tasks: Collection[Mapping[str, Any]], policy: Scheduler, progress: Mapping[str, tuple[int, int]]
) -> dict[str, tuple[Any, ...]]:
    """Each open task's place in the enforced order, a lower one going first: the order the held picks launch in."""
    depths, held_alone = _depths(tasks), _held_alone(tasks)
    return {
        task["id"]: _enforced_key(
            task,
            _nearly_done(task, progress),
            held_alone[task["id"]],
            policy.priority_of(task)[1],
            depths[task["id"]],
        )
        for task in tasks
    }


def _why(blocked_by: str | None) -> str:
    """The refusal a log line gives: the dimension that is full, the missing profile, the freeze or the incident's owner."""
    if blocked_by in (NO_PROFILE, FROZEN):
        return blocked_by
    return f"{blocked_by} full" if blocked_by in Dimension else f"held by incident {blocked_by}"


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
    *,
    log: bool = True,
    refusals_logged: dict[str, str | None] | None = None,
    incidents: Collection[Mapping[str, Any]] = (),
    progress: Mapping[str, tuple[int, int]] | None = None,
) -> list[Decision]:
    """A decision for each workable task of `tasks` in `lane`, the admitted first in enforced order, then the refused.

    The refused follow in that order too, so the first decision is the task that would start first.

    A frozen task is refused `FROZEN` and holds no room. While a `global` incident is open every
    task is refused with its owner as `blocked_by` and holds no room (`incidents` are the owner tasks, each carrying its
    record as `incident`; an incident of any other topic refuses none); the owner and the tasks it depends on stay admissible. A task whose model `TIER_WEIGHTS` does not name is
    refused `NO_PROFILE`, whatever room is left. A blocker is decided first, and every other task is priced against the headroom less the demand of every
    blocker that has a weighed model and fits under every limit, admitted or not, so ordinary work never takes the room a
    waiting blocker needs, and a blocker no room can ever fit holds none. A
    leftover-tier task is priced against the headroom less the demand of every other task admitted, so it starts only
    when nothing else needs the room, and ranks after them.

    `tasks` are all the open tasks, because a task's depth counts the ones waiting on it in other lanes. Each decision is
    logged unless `log` is off, as for a read that only looks. A refusal is logged once while its cause lasts:
    `refusals_logged`, kept by the caller across passes, maps each task already logged to its cause and is trimmed to the
    ones still refused, so a task that is admitted and refused again, or refused for another cause, logs again.
    """
    depths, held_alone = _depths(tasks), _held_alone(tasks)
    dependencies = {task["id"]: task["dependencies"] for task in tasks}
    headroom = {reading.name: reading.limit - reading.use for reading in readings}
    limits = {reading.name: reading.limit for reading in readings}
    decisions, keys = [], {}
    reserved = dict.fromkeys(Dimension, 0.0)
    held = dict.fromkeys(Dimension, 0.0)  # what the blockers need, kept from every other Ready task
    workable = [task for task in tasks if task["workable"] and task["state"] == lane]

    # the blockers first, so the room they hold is known; the decisions last, after the room the others take is known
    for task in sorted(workable, key=lambda task: (not _blocker(task), _leftover(task))):
        need = demand(task, policy)
        first = _blocker(task)
        room = {
            name: headroom[name] - (0 if first else held[name]) - (reserved[name] if _leftover(task) else 0)
            for name in Dimension
        }
        overfit = tuple(name for name in _REFUSAL_ORDER if need[name] and need[name] > room[name])
        if task.get("frozen"):
            blocked_by: str | None = FROZEN
            overfit = ()
        elif owner := _held_by(task, incidents, dependencies):
            blocked_by = owner
            overfit = ()
        elif tier_of(task) not in TIER_WEIGHTS:
            blocked_by = NO_PROFILE
            overfit = ()
        else:
            blocked_by = overfit[0] if overfit else None
        if (
            first
            and (blocked_by is None or blocked_by in Dimension)
            and all(need[name] <= limits[name] for name in Dimension)
        ):
            held = {name: held[name] + need[name] for name in Dimension}
        elif blocked_by is None and not _leftover(task):
            reserved = {name: reserved[name] + need[name] for name in Dimension}
        priority, weight = policy.priority_of(task)
        decision = Decision(
            task["id"], blocked_by is None, blocked_by, need, depths[task["id"]], priority, weight, overfit=overfit
        )
        nearly_done = _nearly_done(task, progress or {})
        keys[decision.task] = _enforced_key(task, nearly_done, held_alone[decision.task], weight, decision.depth)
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
