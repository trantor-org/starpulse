"""The board's rules and watches as the bindings of named policies, and the form the board reads them in.

A rule is a binding on a write hook point that refuses; a watch is a binding on a condition hook point that posts an event, of
the harness machine for a condition about the task's session, which moves no task, else of the board. `policy_of`
reads the bindings of the governing policies into the `Policy` a board is handed, and `guards_of` and `waits_of` give the tables
`judge.compiled_guards` and the task actor's scan read.

A watch names its fact, or has none and is known by its condition on stored fields: `rule_key` is that condition as the
name the tables hold it by, and `tokens` says what it reads.
"""

import json
from collections.abc import Callable, ItemsView, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any, NamedTuple

from starpulse.contracts.policies.triggers import triggers_of

__all__ = [
    "SESSION_FIELDS",
    "Hold",
    "RULES",
    "documents",
    "WATCHES",
    "Policy",
    "PolicyRule",
    "Watch",
    "Watches",
    "guards_of",
    "policy_of",
    "request_name",
    "rule",
    "rule_key",
    "said_by",
    "tokens",
    "waits_of",
    "watch",
    "words_of",
    "write_hooks",
]

#: The named policies the board's rules and watches are bindings of.
RULES = "board-rules"
WATCHES = "board-watches"
#: The fields whose watch looks after the task's session and moves no task.
SESSION_FIELDS = frozenset(
    {"ended_session", "dispatch_held", "open_session", "lost_session", "silent_session", "idle_settle"}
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
    """A guard: the write described by `on`, or by any of a list, is refused with `reason` when `condition` holds."""

    position: int
    on: Mapping[str, Any] | Sequence[Mapping[str, Any]]
    condition: Mapping[str, Any]
    reason: str
    skill: str
    unless_actor: list[str]


#: What a watch says as it moves a task, by `(lane, fact)`, `fact` a name or a `rule_key`: its action's `ask` and `reason`.
Words = Mapping[tuple[str, str], Mapping[str, Any]]
_SAID = ("ask", "reason")


class Hold(NamedTuple):
    """A merge hold: its binding's name, which a held task is told, and its condition as `rule_key` names it."""

    name: str
    condition: str


@dataclass(frozen=True)
class Policy:
    """The rules and watches the governing policies bind, in binding order, the words each watch says, the role key
    each meaning the engine acts on names in their `roles` sections and their merge holds."""

    watches: tuple[Watch, ...] = ()
    rules: tuple[PolicyRule, ...] = ()
    roles: Mapping[str, str] = field(default_factory=dict)
    words: Words = field(default_factory=dict)
    holds: tuple[Hold, ...] = ()


def write_hooks(on: Mapping[str, Any] | Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """The `hook`, and any `also`, of a refusal of the writes `on` describes."""
    first, *also = [{"point": "write", **each} for each in ([on] if isinstance(on, Mapping) else on)]
    return {"hook": first, **({"also": also} if also else {})}


def rule(
    on: Mapping[str, Any] | Sequence[Mapping[str, Any]],
    condition: Mapping[str, Any],
    reason: str,
    skill: str = "",
    unless_actor: Iterable[str] = (),
    name: str | None = None,
) -> dict[str, Any]:
    """The binding that refuses a write `on` describes when `condition` holds."""
    return {
        "name": name or "-".join("".join(c if c.isalnum() else " " for c in reason.lower()).split())[:64] or "rule",
        **write_hooks(on),
        "condition": dict(condition),
        "refuse": {"reason": reason, "skill": skill, "unless_actor": list(unless_actor)},
    }


def rule_key(condition: Mapping[str, Any]) -> str:
    """The name a watch with no fact goes by: its condition, so two that test differently are two names."""
    return json.dumps(condition, sort_keys=True, separators=(",", ":"))


@lru_cache(maxsize=1024)
def tokens(fact: str) -> frozenset[str]:
    """What a watched fact reads: a name reads as itself, a `rule_key` as each field its condition tests, a list's member
    as `field:value` and a test for absence as `!field`."""
    if not fact.startswith("{"):
        return frozenset((fact,))
    return frozenset(_tokens(json.loads(fact), False))


def _tokens(block: Mapping[str, Any], negated: bool) -> Iterator[str]:
    if "subject" in block:
        op, value = block["op"], block.get("value")
        name = f"{block['field']}:{value}" if op == "has" else block["field"]
        absent = op in ("unset", "is_not") or (op == "is" and value is False)
        yield f"!{name}" if negated != absent else name
        return
    for group, blocks in block.items():
        # tests that must not all hold leave each one open, so none of them says a field is there
        either = negated and group == "all" and len(blocks or ()) > 1
        for each in blocks or ():
            found = _tokens(each, negated != (group == "none"))
            yield from (token for token in found if not either or token.startswith("!"))


def watch(lane: str, fact: str, event: str, words: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """The binding that posts `event` when `fact` becomes true in `lane`, `fact` a name or a `rule_key`."""
    action = {
        "kind": "post_event",
        "machine": "harness" if tokens(fact) & SESSION_FIELDS else "board",
        "event": event,
        **(words or {}),
    }
    hook = {"point": "condition", "lane": lane}
    if fact.startswith("{"):
        label = "-".join(sorted(tokens(fact))).replace(":", "-").replace("!", "no-")
        return {"name": f"{lane}-{label}", "hook": hook, "condition": json.loads(fact), "action": action}
    return {"name": f"{lane}-{fact}", "hook": {**hook, "fact": fact}, "action": action}


def request_name(fact: str) -> str:
    """The name a binding's `fact` is watched by: `<kind>_requested` is how a stored policy spells the task's pending
    requests of that kind."""
    kind = fact.removesuffix("_requested")
    return fact if kind == fact else f"requests:{kind}"


def _fact_of(hook: Mapping[str, Any], binding: Mapping[str, Any]) -> str:
    """The name a condition binding is watched by, empty where it has neither a fact nor a condition."""
    if fact := hook.get("fact"):
        return request_name(fact)
    return rule_key(condition) if (condition := binding.get("condition")) else ""


def policy_of(bindings: Sequence[Mapping[str, Any]]) -> Policy:
    """The rules and watches `bindings` hold; a binding on any other hook point is neither."""
    rules: list[PolicyRule] = []
    watches: list[Watch] = []
    words: dict[tuple[str, str], Mapping[str, Any]] = {}
    holds: list[Hold] = []
    for each in bindings:
        triggers = triggers_of(each)
        if "refuse" in each and (
            on := [
                {key: value for key, value in hook.items() if key != "point"} or {"write": True}
                for hook in triggers
                if hook["point"] == "write"
            ]
        ):
            refuse = each["refuse"]
            rules.append(
                PolicyRule(
                    len(rules),
                    on if len(on) > 1 else on[0],
                    each["condition"],
                    refuse["reason"],
                    refuse.get("skill", ""),
                    list(refuse.get("unless_actor", [])),
                )
            )
            continue
        if each.get("action", {}).get("kind") == "await_merge":
            holds.append(Hold(each["name"], rule_key(each.get("condition") or {"all": []})))
            continue
        for hook in triggers:
            if (
                hook["point"] == "condition"
                and (fact := _fact_of(hook, each))
                and _watches(fact, action := each.get("action", {}))
            ):
                watches.append(Watch(hook["lane"], fact, action["event"], len(watches)))
                if said := {key: action[key] for key in _SAID if action.get(key)}:
                    words[hook["lane"], fact] = said
    return Policy(tuple(watches), tuple(rules), words=words, holds=tuple(holds))


def _watches(fact: str, action: Mapping[str, Any]) -> bool:
    """Whether `action` is a watch on `fact`: it posts a board event, or for a session field a harness one. A stored
    policy may still post a session field's event to the board."""
    machines = ("board", "harness") if tokens(fact) & SESSION_FIELDS else ("board",)
    return action.get("kind") == "post_event" and action.get("machine") in machines


def guards_of(policy: Policy) -> list[dict[str, Any]]:
    """The policy's rules as the tables `judge.compiled_guards` reads, in binding order."""
    return [
        {"on": r.on, "condition": r.condition, "reason": r.reason, "skill": r.skill, "unless_actor": r.unless_actor}
        for r in sorted(policy.rules, key=lambda rule: rule.position)
    ]


def waits_of(policy: Policy) -> dict[str, dict[str, str]]:
    """Each lane's watched facts as `{lane: {fact: event}}`, the first fact holding winning."""
    waits: dict[str, dict[str, str]] = {}
    for watch in sorted(policy.watches, key=lambda w: (w.lane, w.position)):
        waits.setdefault(watch.lane, {})[watch.fact] = watch.event
    return waits


def words_of(policy: Policy) -> Words:
    """What each watch of the policy says as it moves a task."""
    return policy.words


def said_by(words: Words, lane: str, name: str) -> Mapping[str, Any]:
    """What the watch in `lane` that reads `name` says: its fact, or a field its condition tests."""
    return next((said for (at, fact), said in words.items() if at == lane and name in tokens(fact)), {})


class Watches(Mapping[str, Mapping[str, str]]):
    """The lanes' watched facts, their `words` and the merge `holds` as `reread` last found them; a board replaces `read`
    once it has an event log.

    A reread swaps the whole table, so a reader on another thread iterates one version of it."""

    def __init__(
        self, held: Mapping[str, Mapping[str, str]], words: Words | None = None, holds: tuple[Hold, ...] = ()
    ) -> None:
        self._held, self.words, self.holds = held, words or {}, holds
        self.read: Callable[[], tuple[Mapping[str, Mapping[str, str]], Words, tuple[Hold, ...]]] = lambda: (
            self._held,
            self.words,
            self.holds,
        )

    def reread(self) -> None:
        self._held, self.words, self.holds = self.read()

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
            rule(r.on, r.condition, r.reason, r.skill, r.unless_actor)
            for r in sorted(policy.rules, key=lambda r: r.position)
        ]
    )
    watches = named(
        [
            watch(w.lane, w.fact, w.event, policy.words.get((w.lane, w.fact)))
            for w in sorted(policy.watches, key=lambda w: (w.lane, w.position))
        ]
    )
    return [{"name": name, "on": True, "bindings": held} for name, held in ((RULES, rules), (WATCHES, watches)) if held]
