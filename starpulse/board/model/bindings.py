"""The board's rules and watches as the bindings of named policies, and the form the board reads them in.

A rule is a binding on a write hook point that refuses; a watch is a binding on a condition hook point that posts an event, of
the harness machine for a condition about the task's session, which moves no task, else of the board. `policy_of`
reads the bindings of the governing policies into the `Policy` a board is handed, and `guards_of` and `waits_of` give the tables
`judge.compiled_guards` and the task actor's scan read.
"""

from collections.abc import Callable, ItemsView, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

__all__ = [
    "SESSION_FACTS",
    "RULES",
    "documents",
    "WATCHES",
    "Policy",
    "PolicyRule",
    "Watch",
    "Watches",
    "guards_of",
    "policy_of",
    "rule",
    "waits_of",
    "watch",
]

#: The named policies the board's rules and watches are bindings of.
RULES = "board-rules"
WATCHES = "board-watches"
#: The facts whose watch looks after the task's session and moves no task.
SESSION_FACTS = frozenset(
    {"session_ended", "session_pinned", "session_open", "session_lost", "session_silent", "settled_idle"}
)


@dataclass(frozen=True)
class Watch:
    """The task actor fires `event` from `lane` when `fact` holds; `position` orders a lane's facts, first holding wins."""

    lane: str
    fact: str
    event: str
    position: int


@dataclass(frozen=True)
class PolicyRule:
    """A guard: the write described by `on` must meet `require`, else it is refused with `reason`."""

    position: int
    on: Mapping[str, Any]
    require: Mapping[str, Any]
    reason: str
    skill: str
    unless_actor: list[str]


@dataclass(frozen=True)
class Policy:
    """The rules and watches the governing policies bind, in binding order, and the role key each meaning the engine
    acts on names in their `roles` sections."""

    watches: tuple[Watch, ...] = ()
    rules: tuple[PolicyRule, ...] = ()
    roles: Mapping[str, str] = field(default_factory=dict)


def rule(
    on: Mapping[str, Any],
    require: Mapping[str, Any],
    reason: str,
    skill: str = "",
    unless_actor: Iterable[str] = (),
    name: str | None = None,
) -> dict[str, Any]:
    """The binding that refuses a write `on` describes unless the task meets `require`."""
    return {
        "name": name or "-".join("".join(c if c.isalnum() else " " for c in reason.lower()).split())[:64] or "rule",
        "hook": {"point": "write", **on},
        "condition": {"none_of": [dict(require)]},
        "refuse": {"reason": reason, "skill": skill, "unless_actor": list(unless_actor)},
    }


def watch(lane: str, fact: str, event: str) -> dict[str, Any]:
    """The binding that posts `event` when `fact` becomes true in `lane`."""
    return {
        "name": f"{lane}-{fact}",
        "hook": {"point": "condition", "lane": lane, "fact": fact},
        "action": {"kind": "post_event", "machine": "harness" if fact in SESSION_FACTS else "board", "event": event},
    }


def policy_of(bindings: Sequence[Mapping[str, Any]]) -> Policy:
    """The rules and watches `bindings` hold; a binding on any other hook point is neither."""
    rules: list[PolicyRule] = []
    watches: list[Watch] = []
    for each in bindings:
        hook = each["hook"]
        if hook["point"] == "write" and "refuse" in each:
            refuse = each["refuse"]
            on = {key: value for key, value in hook.items() if key != "point"} or {"write": True}
            rules.append(
                PolicyRule(
                    len(rules),
                    on,
                    _required(each["condition"]),
                    refuse["reason"],
                    refuse.get("skill", ""),
                    list(refuse.get("unless_actor", [])),
                )
            )
        elif hook["point"] == "condition" and _watches(hook["fact"], action := each.get("action", {})):
            watches.append(Watch(hook["lane"], hook["fact"], action["event"], len(watches)))
    return Policy(tuple(watches), tuple(rules))


def _watches(fact: str, action: Mapping[str, Any]) -> bool:
    """Whether `action` is a watch on `fact`: it posts a board event, or for a session fact a harness one. A stored
    policy may still post a session fact's event to the board."""
    machines = ("board", "harness") if fact in SESSION_FACTS else ("board",)
    return action.get("kind") == "post_event" and action.get("machine") in machines


def _required(refused_when: Mapping[str, Any]) -> Mapping[str, Any]:
    """What a task must meet for a refusal whose condition is `refused_when` not to hold: `x` for a `none_of: [x]`, else the negation."""
    inner = refused_when.get("none_of")
    return inner[0] if isinstance(inner, list) and len(inner) == 1 else {"none_of": [refused_when]}


def guards_of(policy: Policy) -> list[dict[str, Any]]:
    """The policy's rules as the tables `judge.compiled_guards` reads, in binding order."""
    return [
        {"on": r.on, "require": r.require, "reason": r.reason, "skill": r.skill, "unless_actor": r.unless_actor}
        for r in sorted(policy.rules, key=lambda rule: rule.position)
    ]


def waits_of(policy: Policy) -> dict[str, dict[str, str]]:
    """Each lane's watched facts as `{lane: {fact: event}}`, the first fact holding winning."""
    waits: dict[str, dict[str, str]] = {}
    for watch in sorted(policy.watches, key=lambda w: (w.lane, w.position)):
        waits.setdefault(watch.lane, {})[watch.fact] = watch.event
    return waits


class Watches(Mapping[str, Mapping[str, str]]):
    """The lanes' watched facts as `reread` last found them; a board replaces `read` once it has an event log.

    A reread swaps the whole table, so a reader on another thread iterates one version of it."""

    def __init__(self, held: Mapping[str, Mapping[str, str]]) -> None:
        self._held = held
        self.read: Callable[[], Mapping[str, Mapping[str, str]]] = lambda: held

    def reread(self) -> None:
        self._held = self.read()

    def __getitem__(self, lane: str) -> Mapping[str, str]:
        return self._held[lane]

    def __iter__(self) -> Iterator[str]:
        return iter(self._held)

    def __len__(self) -> int:
        return len(self._held)

    def items(self) -> ItemsView[str, Mapping[str, str]]:
        return self._held.items()  # one version's pairs, though a reread lands as they are read


def documents(policy: Policy) -> list[dict[str, Any]]:
    """The two named policies that hold `policy`: `board-rules` and `board-watches`, each on and in binding order, a repeated
    binding name suffixed by its count so a policy's bindings are named apart. A policy with no rule or no watch has no document for it."""

    def named(held: list[dict[str, Any]]) -> list[dict[str, Any]]:
        taken: set[str] = set()
        for each in held:
            name, count = each["name"], 1
            while name in taken:
                count += 1
                name = f"{each['name']}-{count}"
            taken.add(name)
            each["name"] = name
        return held

    rules = named(
        [
            rule(r.on, r.require, r.reason, r.skill, r.unless_actor)
            for r in sorted(policy.rules, key=lambda r: r.position)
        ]
    )
    watches = named(
        [watch(w.lane, w.fact, w.event) for w in sorted(policy.watches, key=lambda w: (w.lane, w.position))]
    )
    return [{"name": name, "on": True, "bindings": held} for name, held in ((RULES, rules), (WATCHES, watches)) if held]
