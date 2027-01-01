"""Whether a policy binding acts on a moment, decided from plain facts: no store is read here."""

import json
import logging
from collections.abc import Collection, Iterator, Mapping, Sequence
from typing import Any, NamedTuple

from _starpulse_machines import Conditions

from starpulse.contracts.policies.triggers import triggers_of
from starpulse.contracts.values.state_values import LaunchState
from starpulse.event_log.store.actor_history import SETTLE_KINDS
from starpulse.event_log.store.policy_registry import PolicyVersion
from starpulse.harness.model.harness import LAUNCH
from starpulse.pulls.model.hooks import matches

__all__ = ["LAUNCH_STEPS", "MAX_CHAIN", "Act", "Running", "Skip", "compiled", "decide", "matching", "told"]

logger = logging.getLogger(__name__)

#: How many policy actions may follow one another from a moment no policy action caused; a moment this deep acts on nothing.
MAX_CHAIN = 3
#: The actions `launch` carries out itself on a launch's facts, which the facts' own moments leave to it.
LAUNCH_STEPS = ("make_workspace", "launch")


class Running(NamedTuple):
    """The governing policies that are on, with each action binding's condition compiled, numbered by (policy, binding)."""

    policies: list[PolicyVersion]
    conditions: Conditions
    numbers: dict[tuple[str, str], int]
    has_wake_rule: bool  # a binding wakes, so a release's session is its to tell or start


class Act(NamedTuple):
    """The binding acts."""

    #: The pull requests its condition holds for, each alone; None for a condition that reads none.
    pulls: list[Mapping[str, Any]] | None


class Skip(NamedTuple):
    """The binding does nothing."""

    too_deep: bool = False  # its condition holds, and the chain limit refused it


def compiled(policies: list[PolicyVersion]) -> Running:
    conditions, numbers, has_wake_rule = Conditions(), {}, False
    for policy in policies:
        name = policy.document["name"]
        for binding in policy.document["bindings"]:
            if "action" not in binding:
                continue
            # a wake for a due session restarts one the actor found, and no release is its to tell
            release = binding["action"]["kind"] == "wake" and any(
                each.get("field") != "session_due" for each in triggers_of(binding)
            )
            has_wake_rule = has_wake_rule or release
            try:  # a binding with no condition is an empty group, which holds
                numbers[name, binding["name"]] = conditions.add(json.dumps(binding.get("condition") or {"all": []}))
            except ValueError as error:
                logger.warning(
                    "policy %s binding %s never runs, its condition does not compile: %s", name, binding["name"], error
                )
    return Running(policies, conditions, numbers, has_wake_rule)


def _met(triggers: Sequence[Mapping[str, Any]], raised: Mapping[str, Any]) -> bool:
    return any(matches(declared, raised) for declared in triggers)


def matching(
    running: Running, hook: Mapping[str, Any], earlier: Sequence[Mapping[str, Any]] = ()
) -> Iterator[tuple[PolicyVersion, dict[str, Any], int]]:
    """Each binding on `hook` whose condition compiled, with its policy and its condition's number. `earlier` are the
    hook points the same moment raised before `hook`: a binding one of them met is left out, so it acts at most once for
    the moment, at the first that meets any of its triggers."""
    for policy in running.policies:
        for binding in policy.document["bindings"]:
            triggers = triggers_of(binding)
            if not _met(triggers, hook) or any(_met(triggers, each) for each in earlier):
                continue
            if (number := running.numbers.get((policy.document["name"], binding["name"]))) is not None:
                yield policy, binding, number


def told(facts: Mapping[str, Sequence[Mapping[str, Any]]], reads: Sequence[tuple[str, str]]) -> str:
    """`facts` as a condition takes them: of each subject's records, the fields `reads` names."""
    return json.dumps(
        {
            subject: [{field: record.get(field) for named, field in reads if named == subject} for record in records]
            for subject, records in facts.items()
        },
        default=str,
    )


def decide(
    binding: Mapping[str, Any],
    hook: Mapping[str, Any],
    facts: Mapping[str, Sequence[Mapping[str, Any]]],
    depth: int,
    asked: Collection[tuple[str, int]],
    *,
    conditions: Conditions,
    number: int,
) -> Act | Skip:
    """What `binding` does at `hook` on `facts`, `depth` policy actions behind the moment and `asked` the pull requests
    it has already asked to merge. `conditions` holds the binding's condition as `number`."""
    reads = conditions.reads(number)
    if not conditions.holds(number, told(facts, reads)):
        return Skip()
    kind = binding["action"]["kind"]
    if depth >= MAX_CHAIN and kind not in SETTLE_KINDS:  # a sleep or wake writes nothing, so it extends no chain
        return Skip(too_deep=True)
    if hook.get("machine") == LAUNCH.name and kind in LAUNCH_STEPS and hook.get("to") != LaunchState.FAILED:
        return Skip()
    if not any(subject == "pull_request" for subject, _ in reads):
        return Act(None)
    # a task delivers many pull requests: a merge takes only those the condition holds for, each alone
    meeting = [
        record
        for record in facts["pull_request"]
        if conditions.holds(number, told({**facts, "pull_request": [record]}, reads))
    ]
    if kind == "merge_pull_requests":
        meeting = [record for record in meeting if (record["repo"], record["number"]) not in asked]
    return Act(meeting)
