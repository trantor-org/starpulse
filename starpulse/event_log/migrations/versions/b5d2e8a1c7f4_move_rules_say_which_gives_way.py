"""Write into each stored move rule which rules of its lane it gives way to, and store the rules StarPulse shipped in code.

The order the code held becomes tests in the conditions. A shipped rule goes in the policy whose roles name its lane,
unless a stored rule stood in its place. A changed policy gets a new version, and its older ones stay as history.

Revision ID: b5d2e8a1c7f4
Revises: c4a8e1f7b2d6
"""

import json
from collections.abc import Callable, Iterator, Mapping, Sequence
from datetime import UTC, datetime
from hashlib import sha256
from typing import Any, NamedTuple
from uuid import uuid7

import sqlalchemy as sa
from alembic import op

revision: str = "b5d2e8a1c7f4"
down_revision: str | tuple[str, ...] | None = "c4a8e1f7b2d6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_POLICIES = sa.table("policies", sa.column("id", sa.String), sa.column("hash", sa.String))
_VERSIONS = sa.table(
    "policy_versions",
    sa.column("id", sa.String),
    sa.column("policy_id", sa.String),
    sa.column("hash", sa.String),
    sa.column("document", sa.JSON),
    sa.column("created_on", sa.DateTime),
)
_MACHINES = sa.table("machines", sa.column("id", sa.String), sa.column("name", sa.String))
_ACTIVE = sa.table("machine_active", sa.column("machine_id", sa.String), sa.column("machine_version_id", sa.String))
_MACHINE_VERSIONS = sa.table("machine_versions", sa.column("id", sa.String), sa.column("document", sa.JSON))

Block = Mapping[str, Any]

#: The order the code held, first winning: a rule took the line naming the most fields it tests.
_ORDER = tuple(
    frozenset(line.split())
    for line in (
        "failing_pulls",
        "finished_merge",
        "finished_unmerged",
        "closed_pulls",
        "requests:ask",
        "unblocked question",
        "open_dependencies",
        "requests:wait",
        "stale_owner",
        "board_start_failure",
        "ready_pulls",
        "unblocked reviewable",
        "owed_criteria",
        "resumed_phase",
        "draft_pulls",
        "conflicting_pulls",
        "unmet_sign_off",
        "unproven",
        "dispatch_in",
        "failed_start",
        "lost_again",
        "moot_question",
        "unblocked !question",
        "unused_answer",
        "unblocked",
        "heard_waits",
        "past_deadline",
    )
)
#: The requests carried out before a lane was chosen, in the order they were read.
_CARRIED = ("archive", "close", "freeze", "unfreeze", "move")
_SESSION = frozenset(
    ("ended_session", "dispatch_held", "open_session", "lost_session", "silent_session", "idle_settle")
)
#: The fields whose shipped rule gave way only to a stored rule testing the same field.
_OWN_RULE = _SESSION | frozenset(
    (
        *("finished_merge", "finished_unmerged", "closed_pulls", "ready_pulls", "failing_pulls", "draft_pulls"),
        *("conflicting_pulls", "resumed_phase", "stale_owner", "dispatch_in", "failed_start", "lost_again"),
        "board_start_failure",
    )
)
#: The shipped rules: the meaning of the lane, the event, and the fields tested, `!` for one tested as unset.
SHIPPED = tuple(
    (meaning, event, tuple(fields.split()))
    for meaning, event, fields in (
        ("working", "DEFER", "requests:ask"),
        ("waiting", "REASK", "unblocked question"),
        ("working", "DEFER", "unmet_sign_off"),
        ("waiting", "REASK", "unmet_sign_off"),
        ("review", "DEMOTE", "unmet_sign_off"),
        ("working", "PARK_ON_CRITERIA", "unproven"),
        ("attention", "PARK_ON_CRITERIA", "unproven"),
        ("review", "PARK_ON_CRITERIA", "unproven"),
        ("ready", "WAIT_ON_DEPS", "open_dependencies"),
        ("working", "PARK_ON_TASK", "open_dependencies"),
        ("attention", "WAIT_ON_DEPS_LATE", "open_dependencies"),
        ("review", "WAIT_ON_DEPS_LATE", "open_dependencies"),
        ("working", "PARK_ON_CRITERIA", "requests:wait"),
        ("attention", "PARK_ON_CRITERIA", "requests:wait"),
        ("review", "PARK_ON_CRITERIA", "requests:wait"),
        ("waiting", "DEPS_DONE_REVIEW", "reviewable unblocked"),
        ("review", "SEND_BACK", "owed_criteria"),
        ("attention", "RESUME", "moot_question"),
        ("attention", "RESUME", "!question dependency_finished unblocked"),
        ("attention", "RESUME", "unused_answer"),
        ("waiting", "DEPS_DONE", "unblocked"),
        ("waiting", "CRITERIA_MET", "heard_waits"),
        ("waiting", "OVERDUE", "past_deadline"),
        *((lane, "MERGED", "finished_merge") for lane in ("ready", "working", "attention", "review", "waiting")),
        *((lane, "FINISHED", "finished_unmerged") for lane in ("ready", "working", "attention", "review", "waiting")),
        *((lane, "PR_CLOSED_UNMERGED", "closed_pulls") for lane in ("ready", "working", "review", "waiting")),
        ("ready", "CLOSE", "stale_owner"),
        ("ready", "WAIT_ON_DEPS", "board_start_failure"),
        ("working", "PARK_ON_CRITERIA", "board_start_failure"),
        ("review", "PARK_ON_CRITERIA", "board_start_failure"),
        ("working", "REVIEW", "ready_pulls"),
        ("attention", "REVIEW", "ready_pulls"),
        ("review", "SEND_BACK", "resumed_phase"),
        ("ready", "CLAIM", "dispatch_in"),
        ("attention", "RESUME", "dispatch_in"),
        ("ready", "START_FAILED", "failed_start"),
        ("working", "START_FAILED", "failed_start"),
        ("review", "START_FAILED", "failed_start"),
        ("working", "NO_PROGRESS", "lost_again"),
    )
)


class Rule(NamedTuple):
    """A rule that moves a task out of `lane`: its event, its condition and the lanes the event leads to."""

    lane: str
    event: str
    condition: Block
    targets: frozenset[str]


def _test(field: str) -> dict[str, Any]:
    name, _, member = field.removeprefix("!").partition(":")
    if member:
        return {"subject": "task", "field": name, "op": "has", "value": member}
    return {"subject": "task", "field": name, "op": "unset" if field.startswith("!") else "set"}


_TURN = _test("open_turn")


def shipped_condition(fields: Sequence[str]) -> dict[str, Any]:
    return {"all": [_test(field) for field in fields]}


def _tokens(block: Block, negated: bool = False) -> Iterator[str]:
    if "subject" in block:
        op, value = block["op"], block.get("value")
        name = f"{block['field']}:{value}" if op == "has" else block["field"]
        absent = op in ("unset", "is_not") or (op == "is" and value is False)
        yield f"!{name}" if negated != absent else name
        return
    for group, blocks in block.items():
        for each in blocks or ():
            yield from _tokens(each, negated != (group == "none"))


def _place(condition: Block) -> int:
    """The place of a rule in the order: a carried request's first, then its line, one no line names last."""
    reads = frozenset(_tokens(condition))
    for at, kind in enumerate(_CARRIED):
        if f"requests:{kind}" in reads:
            return at - len(_CARRIED)
    matched = [(len(line), -at) for at, line in enumerate(_ORDER) if line <= reads]
    return -max(matched)[1] if matched else len(_ORDER)


def _tests(condition: Block) -> list[Block]:
    return list(condition["all"]) if list(condition) == ["all"] else [condition]


def _fails(tests: list[Block]) -> Block:
    """The test that not all of `tests` hold."""
    if len(tests) == 1 and tests[0].get("op") in ("set", "unset"):
        return {**tests[0], "op": "unset" if tests[0]["op"] == "set" else "set"}
    return {"none": tests if len(tests) == 1 else [{"all": tests}]}


def _asked(*kinds: str) -> list[Block]:
    return [_test(f"requests:{kind}") for kind in kinds]


def _carried(kind: str, kinds: Sequence[str]) -> list[Block]:
    """What a rule carrying out a `kind` request tests of the lane's other request `kinds`. A frozen task takes only a
    freeze or its lift; any other takes an archive or a close first."""
    ending = [each for each in ("archive", "close") if each in kinds]
    freezing = [each for each in ("freeze", "unfreeze") if each in kinds]
    before = _CARRIED[: _CARRIED.index(kind)]
    tests: list[Block] = []
    if kind in ("archive", "close"):
        if above := [each for each in ending if each in before]:
            tests.append({"none": _asked(*above)})
        if freezing:
            tests.append({"any": [{**_test("frozen"), "op": "unset"}, {"none": _asked(*freezing)}]})
        return tests
    if kind == "move":
        return [{"none": _asked(*above)}] if (above := [*ending, *freezing]) else []
    if above := [each for each in freezing if each in before]:
        tests.append({"none": _asked(*above)})
    if ending:
        tests.append({"any": [_test("frozen"), {"none": _asked(*ending)}]})
    return tests


def giving_way(rules: Sequence[Rule], attention: str | None) -> list[Block]:
    """The condition of each of a lane's `rules`, in the same order, testing beside its own that no rule above it in the
    order holds. A rule into the `attention` lane waits for the running turn, and the rules below it do not."""
    places = [(_place(rule.condition), at) for at, rule in enumerate(rules)]
    kinds = {_CARRIED[place]: at for place, at in places if place < 0}  # -5..-1 index the kinds from the end
    asks = [rule.targets == {attention} for rule in rules]
    found: list[Block] = []
    for at, rule in enumerate(rules):
        own = _tests(rule.condition)
        if places[at][0] < 0:
            kind = _CARRIED[places[at][0]]
            others = [each for each in _CARRIED if each in kinds and each != kind]
            found.append({"all": [*own, *_carried(kind, others)]})
            continue
        above: list[Block] = [{"none": _asked(*(each for each in _CARRIED if each in kinds))}] if kinds else []
        for place, other in sorted(places):
            if place < 0 or (place, other) >= places[at] or rules[other].targets == {rule.lane}:
                continue
            fails = _fails([each for each in _tests(rules[other].condition) if each not in own])
            above.append({"any": [_TURN, fails]} if asks[other] and not asks[at] else fails)
        waits = [{**_TURN, "op": "unset"}] if asks[at] else []
        found.append({"all": [each for each in [*above, *waits] if each not in own] + own})
    return found


def _condition(binding: Block) -> Block | None:
    """What a stored rule tests; an old one that names a pending request tests for it."""
    fact = binding["hook"].get("fact") or ""
    kind = fact.removesuffix("_requested")
    return binding.get("condition") or (shipped_condition([f"requests:{kind}"]) if kind != fact else None)


def _moves(binding: Block) -> bool:
    action = binding.get("action") or {}
    return (
        binding["hook"]["point"] == "condition"
        and action.get("kind") == "post_event"
        and action.get("machine") == "board"
        and (condition := _condition(binding)) is not None
        and not frozenset(_tokens(condition)) & _SESSION
    )


def missing(
    bindings: Sequence[Block], lanes: Mapping[str, str], targets: Callable[[str, str], frozenset[str]]
) -> list[dict[str, Any]]:
    """The shipped rules the board runs that no rule of `bindings` stands in the place of, as bindings."""
    ruled = set()
    for each in filter(_moves, bindings):
        if "fact" not in each["hook"]:
            for field in frozenset(_tokens(each["condition"])) & _OWN_RULE or {""}:
                ruled.add((each["hook"]["lane"], each["action"]["event"], field))
    held = [(each["hook"]["lane"], _condition(each)) for each in bindings if _moves(each)]
    found = []
    for meaning, event, fields in SHIPPED:
        lane, condition = lanes.get(meaning), shipped_condition(fields)
        field = next((each for each in fields if each in _OWN_RULE), "")
        if lane and targets(lane, event) and (lane, event, field) not in ruled and (lane, condition) not in held:
            name = f"{lane}-{'-'.join(sorted(fields))}".replace(":", "-").replace("!", "no-")
            action = {"kind": "post_event", "machine": "board", "event": event}
            hook = {"point": "condition", "lane": lane}
            found.append({"name": name, "hook": hook, "condition": condition, "action": action})
    return found


def rewritten(
    bindings: Sequence[Block], attention: str | None, targets: Callable[[str, str], frozenset[str]]
) -> list[Block]:
    """`bindings` with each rule that moves a task testing which rules of its lane it gives way to."""
    found = list(bindings)
    by_lane: dict[str, list[int]] = {}
    for at, each in enumerate(found):
        if _moves(each):
            by_lane.setdefault(each["hook"]["lane"], []).append(at)
    for lane, places in by_lane.items():
        rules = [
            Rule(lane, event, _condition(found[at]) or {}, targets(lane, event))
            for at in places
            for event in [found[at]["action"]["event"]]
        ]
        for at, condition in zip(places, giving_way(rules, attention), strict=True):
            hook = {key: value for key, value in found[at]["hook"].items() if key != "fact"}
            found[at] = {**found[at], "hook": hook, "condition": condition}
    return found


def _board(db: sa.Connection) -> Mapping[str, Any] | None:
    query = (
        sa.select(_MACHINE_VERSIONS.c.document)
        .join(_ACTIVE, _ACTIVE.c.machine_version_id == _MACHINE_VERSIONS.c.id)
        .join(_MACHINES, _MACHINES.c.id == _ACTIVE.c.machine_id)
        .where(_MACHINES.c.name == "board")
    )
    return db.execute(query).scalar()


def upgrade() -> None:
    db = op.get_bind()
    if (board := _board(db)) is None:
        return  # no board ever ran on this store, so no rule moved a task
    held: dict[str, dict[str, Any]] = {}
    for policy, governing in db.execute(sa.select(_POLICIES.c.id, _POLICIES.c.hash)).all():
        query = sa.select(_VERSIONS.c.document).where(_VERSIONS.c.policy_id == policy, _VERSIONS.c.hash == governing)
        document = db.execute(query.order_by(_VERSIONS.c.id.desc()).limit(1)).scalar()
        if document is not None and document.get("on"):
            held[policy] = document
    roles = {meaning: key for each in held.values() for meaning, key in (each.get("roles") or {}).items()}
    lanes = {
        meaning: lane
        for meaning, key in roles.items()
        for lane in [
            next((name for name, s in board["states"].items() if s.get("role") == key and not s.get("hidden")), None)
        ]
        if lane is not None
    }

    def targets(lane: str, event: str) -> frozenset[str]:
        rows = board["events"].get(event) or ()
        return frozenset(
            row["to"] for row in rows if lane == row["from"] or (isinstance(row["from"], list) and lane in row["from"])
        )

    placed = [(policy, each) for policy, document in held.items() for each in document["bindings"]]
    home = next((policy for policy, document in held.items() if document.get("roles")), None)
    if home is not None:
        placed += [(home, each) for each in missing([each for _, each in placed], lanes, targets)]
    bindings = rewritten([each for _, each in placed], lanes.get("attention"), targets)
    for policy, document in held.items():
        kept = [each for (owner, _), each in zip(placed, bindings, strict=True) if owner == policy]
        if kept == document["bindings"]:
            continue
        spelled = {**document, "bindings": kept}
        # the hash a write of this document takes, so the owner's next apply of the same one changes nothing
        digest = sha256(json.dumps(spelled, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        written = datetime.now(UTC).replace(tzinfo=None)
        row = {"id": str(uuid7()), "policy_id": policy, "hash": digest, "document": spelled, "created_on": written}
        db.execute(_VERSIONS.insert().values(row))
        db.execute(_POLICIES.update().where(_POLICIES.c.id == policy).values(hash=digest))


def downgrade() -> None:
    """Nothing to undo: the previous release applies its own policy files over these."""
