"""Spell each stored write rule and machine guard in the shared condition blocks.

A policy that binds a write refusal gets a new version of it, and its older versions keep their spelling as history. A
machine version has its guards rewritten where it is kept, since every stored definition has to stay loadable.

Revision ID: f3a8c1d6b9e4
Revises: d3a8f6c1e5b9
"""

import json
import re
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from hashlib import sha256
from typing import Any
from uuid import uuid7

import sqlalchemy as sa
from alembic import op

revision: str = "f3a8c1d6b9e4"
down_revision: str | tuple[str, ...] | None = "d3a8f6c1e5b9"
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
_MACHINE_VERSIONS = sa.table("machine_versions", sa.column("id", sa.String), sa.column("document", sa.JSON))

_GROUPS = {"all_of": "all", "any_of": "any", "none_of": "none"}
_LISTS = frozenset(
    {
        "acceptance_criteria",
        "checked_criteria",
        "comments",
        "dependencies",
        "documentation",
        "labels",
        "needs_attention",
        "operator_answer",
        "owed_answer",
        "references",
        "start_criteria",
        "stuck_lifts",
        "unchecked_criteria",
        "unchecked_word_criteria",
        "waits",
    }
)
_STATES = re.compile(r"\^(?:\(\?:)?([\w |]+?)\)?\$")
#: A `not_matching` source that finds task keys (`\bPROJ-\d+\b`), so a match is a task the text names.
_TASK_KEYS = re.compile(r"\\b[A-Z]+-\\d\+\\b")


def _test(subject: str, field: str, op_: str, value: Any = None) -> dict[str, Any]:
    test = {"subject": subject, "field": field, "op": op_}
    return test if value is None else {**test, "value": value}


def _all(*blocks: Any) -> Any:
    return blocks[0] if len(blocks) == 1 else {"all": list(blocks)}


def _any(*blocks: Any) -> dict[str, Any]:
    return {"any": list(blocks)}


def _none(*blocks: Any) -> dict[str, Any]:
    return {"none": list(blocks)}


def _key(state: str) -> str:
    return state.strip().lower().replace(" ", "_")


def _before(block: Mapping[str, Any]) -> dict[str, Any]:
    """`block` read over the task the write replaces."""
    if "subject" in block:
        if block["subject"] != "task":
            raise ValueError(f"`before` reads fields of the task, not {block['subject']}")
        return {**block, "subject": "task_before"}
    ((group, blocks),) = block.items()
    return {group: [_before(each) for each in blocks]}


def _field(spec: Mapping[str, Any]) -> Any:
    name = "waits" if spec["field"] == "start_criteria" else spec["field"]
    matches, allowed, clean = spec.get("matches"), spec.get("in"), spec.get("not_matching")
    least = spec.get("min", 0 if clean is not None and matches is None and allowed is None else 1)
    if least == 0 and (matches is not None or allowed is not None):
        raise ValueError(f"field {name}: `min` of 0 has no form in blocks")
    blocks: list[Any] = []
    if name == "status" and (matches is not None or allowed is not None):
        states = allowed
        if states is None:
            found = _STATES.fullmatch(str(matches))
            if found is None:
                raise ValueError(f"the status pattern {matches!r} names no list of states")
            states = found[1].split("|")
        blocks.append(_test("task", name, "in", [_key(state) for state in states]))
    elif allowed is not None:
        if matches is not None or least != 1:
            raise ValueError(f"field {name}: `in` stands alone")
        # a list meets `in` when one of its items is allowed
        items = [_test("task", name, "has", each) for each in allowed]
        blocks.append(_any(*items) if name in _LISTS else _test("task", name, "in", allowed))
    elif matches is not None:
        if least > 1:
            blocks.append(_test("task", name, "at_least", {"count": least, "matches": matches}))
        else:
            blocks.append(_test("task", name, "matches", matches))
    elif least > 1:
        blocks.append(_test("task", name, "at_least", least))
    elif least == 1:
        in_list = name in _LISTS
        blocks.append(_test("task", name, "set") if in_list else _test("task", name, "matches", r"\S"))
    if clean is not None:
        if "except_self" in spec or "except_in" in spec:
            exempt = [_key(state) for state in spec.get("except_in", ())]
            if not (spec.get("except_self") and exempt == ["done"] and _TASK_KEYS.fullmatch(clean)):
                raise ValueError(f"field {name}: `except_self` and `except_in` have a form only for named tasks")
            # StarPulse reads the task keys a text names as `named_task`, never the task's own
            blocks.append(_none(_test("named_task", "done", "is", False)))
        else:
            blocks.append(_test("task", name, "no_match", clean))
    return _all(*blocks)


def _label(spec: Mapping[str, Any]) -> dict[str, Any]:
    if set(spec) == {"contains"}:
        return _test("task", "labels", "has", spec["contains"])
    if set(spec) == {"starts_with"}:
        return _test("task", "labels", "matches", "^" + re.sub(r"([.^$*+?()\[\]{}|\\])", r"\\\1", spec["starts_with"]))
    raise ValueError("a label `prefix` has no form in blocks")


def _pulls(subject: str, field: str) -> dict[str, Any]:
    return _none(_test(subject, field, "is", False))


def _archive_cited(spec: Mapping[str, Any]) -> dict[str, Any]:
    prefixes = "|".join(re.sub(r"([.^$*+?()\[\]{}|\\])", r"\\\1", prefix) for prefix in spec["prefixes"])
    asked = f"^(?:{prefixes})"
    exempt = [_key(state) for state in spec["exempt"]]
    return _any(
        _test("task", "last_comment", "no_match", asked),
        _test("task", "status", "is", exempt[0]) if len(exempt) == 1 else _test("task", "status", "in", exempt),
        _none(_test("linked_pull_request", "state", "in", ["OPEN", "MERGED"])),
        _all(
            _none(_test("linked_pull_request", "state", "is", "MERGED")),
            _test("task", "last_comment", "matches", asked + r"\s*\S"),
        ),
    )


def _matrix_profile(_spec: Mapping[str, Any]) -> dict[str, Any]:
    approved = _all(
        _test("task", "profile_model", "is", "standard"),
        _test("task", "acceptance_criteria", "matches", "(?i)^operator approved the render:"),
    )
    return _any(
        _all(_none(approved), _none(_test("task", "off_profile", "is", True))),
        _all(approved, _test("task", "model", "is", "deep"), _test("task", "effort", "is", "high")),
    )


def _lens_verdict(spec: Mapping[str, Any]) -> dict[str, Any]:
    state = spec["state"]
    last = [{"event": spec["passed"], "from": [state, f"{state}_dirty"]}]
    if repassed := spec.get("repassed"):
        last.append({"event": repassed})
    return _any(
        _test("task", "checked_criteria", "matches", spec["matches"]),
        _test("trail", spec["machine"], "last_after", {"last": last, "after": spec["started"]}),
    )


def _only(kind: str, spec: Mapping[str, Any], key: str, value: str) -> None:
    """Refuse a `kind` whose `key` is not `value`, the one its block reads."""
    if spec.get(key) != value:
        raise ValueError(f"{kind} has a form in blocks only with `{key}` {value}")


def _dependencies(spec: Mapping[str, Any]) -> dict[str, Any]:
    states = spec["all_in"]
    keys = [_key(state) for state in ([states] if isinstance(states, str) else states)]
    if keys != ["done"]:  # lane-rule: the state the old stored rule names, read once to respell it
        raise ValueError("dependencies has a form in blocks only with `all_in` Done")
    return _none(_test("dependency_link", "done", "is", False))


def _pulls_changed(_spec: Mapping[str, Any]) -> dict[str, Any]:
    """Retired: it always held."""
    return _any(_test("task", "id", "set"), _test("task", "id", "unset"))


def _acyclic(spec: Mapping[str, Any]) -> dict[str, Any]:
    _only("acyclic", spec, "field", "dependencies")
    loops = [_test("dependency_link", "own", "is", True)]
    if not spec.get("self_only"):
        loops.append(_test("dependency_link", "closes_loop", "is", True))
    return _none(*loops)


def _no_added_dependency(spec: Mapping[str, Any]) -> dict[str, Any]:
    named, _, kind = spec["labelled"].partition("-")
    if named != "kind":
        raise ValueError("no_added_dependency has a form in blocks only for a `kind-` label")
    return _none(_test("added_dependency", "kind", "is", kind))


def _pull_proof(spec: Mapping[str, Any]) -> dict[str, Any]:
    _only("pull_proof", spec, "field", "comments")
    return _none(
        _all(
            _test("linked_pull_request", "number", "set"),
            _test("linked_pull_request", "comment_lines", "no_match", spec["matches"]),
        )
    )


def _compared(op_: str) -> Any:
    def spelled(spec: Mapping[str, Any]) -> dict[str, Any]:
        if op_ != "no_more" and spec.get("matches") is not None:
            raise ValueError(f"`{op_}` with `matches` has no form in blocks")
        return _test("task", spec["field"], op_, spec.get("matches"))

    return spelled


def _unique(spec: Mapping[str, Any]) -> dict[str, Any]:
    if spec["field"] != "source":
        raise ValueError("`unique` has a form in blocks only for `source`")
    return _test("task", "same_source_tasks", "unset")


_PRIMITIVES = {
    "field": _field,
    "label": _label,
    "dependencies": _dependencies,
    "unique": _unique,
    "acyclic": _acyclic,
    "unchanged": _compared("unchanged"),
    "no_more": _compared("no_more"),
    "retained": _compared("retained"),
    "no_implied_dependency": lambda _spec: _none(_test("added_dependency", "implied", "is", True)),
    "no_added_dependency": _no_added_dependency,
    "pull_proof": _pull_proof,
    "matrix_profile": _matrix_profile,
    "archive_cited": _archive_cited,
    "pulls_ready": lambda spec: _pulls("added_pull_request" if spec.get("added") else "linked_pull_request", "ready"),
    "pulls_clear": lambda _spec: _pulls("linked_pull_request", "clear"),
    "pulls_failing": lambda spec: _test(
        "pull_request" if spec.get("delivered") else "linked_pull_request", "failing", "is", True
    ),
    "pulls_linked": lambda _spec: _test("pull_request", "number", "set"),
    "pulls_merged": lambda _spec: _test("pull_request", "state", "is", "MERGED"),
    "pulls_ended": lambda _spec: _pulls("pull_request", "ended"),
    "lens_verdict": _lens_verdict,
    "pulls_changed": _pulls_changed,
}


def blocks(condition: Mapping[str, Any]) -> Any:
    """`condition` in the shared blocks; one already written in them is kept."""
    if "subject" in condition:
        return condition
    ((kind, body),) = condition.items()
    if kind in _GROUPS or kind in _GROUPS.values():
        return {_GROUPS.get(kind, kind): [blocks(each) for each in body]}
    if kind == "before":
        return _any(_test("task_before", "id", "unset"), _before(blocks(body)))
    if kind not in _PRIMITIVES or not isinstance(body, Mapping):
        raise ValueError(f"{kind} has no form in blocks")
    return _PRIMITIVES[kind](body)


def _binding(binding: Mapping[str, Any]) -> Mapping[str, Any]:
    if binding["hook"]["point"] != "write" or "refuse" not in binding:
        return binding
    spelled = blocks(binding["condition"])
    # a binding's condition is a group
    return {**binding, "condition": {"all": [spelled]} if "subject" in spelled else spelled}


def guard(written: Mapping[str, Any]) -> Mapping[str, Any]:
    """A machine guard's `when:` as a group of clauses on the event; one already a group is kept."""
    if "when" not in written:
        return written
    clauses = []
    for field, match in written["when"].items():
        ((kind, value),) = match.items()
        if kind == "exists":
            clauses.append(_test("event", field, "set" if value else "unset"))
        else:
            clauses.append(_test("event", field, {"equals": "is", "in": "in"}[kind], value))
    return {"all": clauses}


def _machine(document: Mapping[str, Any]) -> Mapping[str, Any]:
    if "events" not in document:
        return document
    events = {
        event: [{**move, **{key: guard(move[key]) for key in ("if", "unless") if key in move}} for move in transitions]
        for event, transitions in document["events"].items()
    }
    return {**document, "events": events}


def _governing(db: sa.Connection) -> None:
    for policy, governing in db.execute(sa.select(_POLICIES.c.id, _POLICIES.c.hash)).all():
        query = sa.select(_VERSIONS.c.document).where(_VERSIONS.c.policy_id == policy)
        if governing is not None:
            query = query.where(_VERSIONS.c.hash == governing)
        document = db.execute(query.order_by(_VERSIONS.c.id.desc()).limit(1)).scalar()
        if document is None:
            continue
        spelled = {**document, "bindings": [_binding(each) for each in document["bindings"]]}
        if spelled == document:
            continue
        # the hash a write of this document takes, so the owner's next apply of the same one changes nothing
        digest = sha256(json.dumps(spelled, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        written = datetime.now(UTC).replace(tzinfo=None)
        row = {"id": str(uuid7()), "policy_id": policy, "hash": digest, "document": spelled, "created_on": written}
        db.execute(_VERSIONS.insert().values(row))
        if governing is not None:
            db.execute(_POLICIES.update().where(_POLICIES.c.id == policy).values(hash=digest))


def upgrade() -> None:
    db = op.get_bind()
    _governing(db)
    for version, document in db.execute(sa.select(_MACHINE_VERSIONS.c.id, _MACHINE_VERSIONS.c.document)).all():
        spelled = _machine(document)
        if spelled != document:
            where = _MACHINE_VERSIONS.c.id == version
            db.execute(_MACHINE_VERSIONS.update().where(where).values(document=spelled))


def downgrade() -> None:
    """Nothing to undo: the previous release applies its own policy and machine files over these."""
