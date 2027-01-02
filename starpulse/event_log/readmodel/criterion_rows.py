"""A Task's criterion rows, their proofs and the waits linked to them: a criterion keeps its row, so its `id`, whatever
number it takes."""

import json
from collections import defaultdict
from uuid import uuid7

from sqlalchemy import Connection

from starpulse.contracts.values.task_values import CriteriaKind, DependencyType, ProofKind

#: What a proof holds that its item leaves out: an item of a list no write gave a proof is a word one.
_DEFAULTS = {"proof": ProofKind.WORD, "machine": "", "event": ""}
#: The listed items, one row each, from the one JSON array bound: of two items a task numbers alike, the later one.
_ITEMS = (
    "WITH item AS (SELECT max(key), value ->> 0 AS task_id, value ->> 1 AS n, value ->> 2 AS text, value ->> 3 AS met, "
    "value ->> 4 AS evidence, upper(replace(value ->> 5, '-', '_')) AS type, value ->> 6 AS machine, "
    "value ->> 7 AS event, value ->> 8 AS task_acceptance_criterion_id, value ->> 9 AS proof_id FROM json_each(?1) GROUP BY 2, 3)"
)
_NUMBERED = "FROM item AS i CROSS JOIN task_acceptance_criteria AS c ON c.task_id = i.task_id AND c.n = i.n"
_FIRST = "(SELECT id FROM task_proofs WHERE task_acceptance_criterion_id = c.id ORDER BY n LIMIT 1)"
_MET = "(NOT EXISTS (SELECT 1 FROM task_proofs AS u WHERE u.task_acceptance_criterion_id = c.id AND NOT u.met))"
#: Each writes only what differs. The item's proof is its criterion's first; whether it is met is every proof's, so
#: only a `checked` that says otherwise than the proofs do restates them.
_SAVE = (
    f"{_ITEMS} INSERT INTO task_acceptance_criteria (id, task_id, n, text) "
    "SELECT task_acceptance_criterion_id, task_id, n, text FROM item WHERE true "
    "ON CONFLICT (task_id, n) DO UPDATE SET text = excluded.text WHERE text IS NOT excluded.text",
    f"{_ITEMS} INSERT INTO task_proofs (id, task_acceptance_criterion_id, n, type, met, evidence, machine, event) "
    f"SELECT i.proof_id, c.id, 1, i.type, i.met, i.evidence, i.machine, i.event {_NUMBERED} "
    "WHERE NOT EXISTS (SELECT 1 FROM task_proofs WHERE task_acceptance_criterion_id = c.id)",
    # the rows to restate are read first, so the update seeks them by id and never scans the proofs
    f"{_ITEMS}, changed AS MATERIALIZED (SELECT p.id, i.type, i.evidence, i.machine, i.event {_NUMBERED} "
    f"CROSS JOIN task_proofs AS p ON p.id = {_FIRST} "
    "WHERE (p.type, p.evidence, p.machine, p.event) IS NOT (i.type, i.evidence, i.machine, i.event)) "
    "UPDATE task_proofs SET type = changed.type, evidence = changed.evidence, machine = changed.machine, "
    "event = changed.event FROM changed WHERE task_proofs.id = changed.id",
    # read before any proof is restated, as the first one restated changes what the rest would read
    f"{_ITEMS}, changed AS MATERIALIZED (SELECT c.id, i.met {_NUMBERED} WHERE i.met IS NOT {_MET}) "
    "UPDATE task_proofs SET met = changed.met FROM changed "
    "WHERE task_proofs.task_acceptance_criterion_id = changed.id AND task_proofs.met IS NOT changed.met",
)
_HELD = (
    "SELECT task_id, id, n FROM task_acceptance_criteria "
    "WHERE task_id IN (SELECT value FROM json_each(:tasks)) AND n IS NOT NULL"
)
#: A Task whose wait names a criterion that went or took another number reads as changed: its version moves, so no write
#: over the old read lands and no kept row serves it, and its position, so the feed draws it again.
_TOUCH = (
    "UPDATE tasks SET version = version + 1, seq = (SELECT max(seq) FROM tasks) + 1 WHERE id IN "
    "(SELECT d.task_id FROM task_wait_criteria w JOIN task_relations d ON d.id = w.task_wait_id "
    "WHERE w.task_acceptance_criterion_id IN (SELECT value FROM json_each(:criteria)))"
)
#: A removed criterion takes every wait of its dependency with it: the Task then waits on the whole of it.
_DROP_WAITS = (
    "DELETE FROM task_wait_criteria WHERE task_wait_id IN (SELECT task_wait_id FROM task_wait_criteria "
    "WHERE task_acceptance_criterion_id IN (SELECT value FROM json_each(:criteria)))"
)
_DROP = "DELETE FROM task_acceptance_criteria WHERE id IN (SELECT value FROM json_each(:criteria))"
#: Moved rows go out of the way first, as two may swap numbers.
_ASIDE = "UPDATE task_acceptance_criteria SET n = -n WHERE id IN (SELECT value FROM json_each(:criteria))"
_RENUMBER = "UPDATE task_acceptance_criteria SET n = :n WHERE id = :id"
_UNLINK = "DELETE FROM task_wait_criteria WHERE task_wait_id IN (SELECT id FROM task_relations WHERE task_id = :task)"
_LINK = (
    "INSERT INTO task_wait_criteria (id, task_wait_id, task_acceptance_criterion_id) "
    "SELECT :id, d.id, c.id FROM task_relations d JOIN task_acceptance_criteria c "
    "ON c.task_id = d.related_task_id AND c.n = :n "
    f"WHERE d.task_id = :task AND d.related_task_id = :target AND d.type = '{DependencyType.DEPENDS_ON_TASK}' "
    "ON CONFLICT (task_wait_id, task_acceptance_criterion_id) DO NOTHING"
)
#: A pushback is an unnumbered criterion with one `PUSHBACK` proof, known by its entry's id, so it keeps its row. The
#: listed ones come as `(task, entry id, text, met, evidence, place, entry, criterion id, proof id)`.
_PUSHED = (
    "WITH item AS (SELECT value ->> 0 AS task_id, value ->> 1 AS entry_id, value ->> 2 AS text, value ->> 3 AS met, "
    "value ->> 4 AS evidence, value ->> 5 AS place, value ->> 6 AS entry, value ->> 7 AS task_acceptance_criterion_id, "
    "value ->> 8 AS proof_id FROM json_each(?1))"
)
_KNOWN = (
    "FROM item AS i CROSS JOIN task_acceptance_criteria AS c ON c.task_id = i.task_id AND c.n IS NULL "
    "CROSS JOIN task_proofs AS p ON p.task_acceptance_criterion_id = c.id AND p.entry ->> '$.id' = i.entry_id"
)
_UNKNOWN = f"i.entry_id NOT IN (SELECT i.entry_id {_KNOWN} WHERE c.task_id = i.task_id)"
_DROP_PUSHBACKS = (
    f"{_PUSHED} DELETE FROM task_acceptance_criteria WHERE task_id IN (SELECT value FROM json_each(?2)) "
    f"AND n IS NULL AND id NOT IN (SELECT c.id {_KNOWN})"
)
_SAVE_PUSHBACKS = (
    f"{_PUSHED}, known AS MATERIALIZED (SELECT c.id, i.text {_KNOWN}) "
    "UPDATE task_acceptance_criteria SET text = known.text FROM known "
    "WHERE task_acceptance_criteria.id = known.id AND task_acceptance_criteria.text IS NOT known.text",
    f"{_PUSHED}, known AS MATERIALIZED (SELECT p.id, i.met, i.evidence, i.place, i.entry {_KNOWN}) "
    "UPDATE task_proofs SET met = known.met, evidence = known.evidence, place = known.place, entry = known.entry "
    "FROM known WHERE task_proofs.id = known.id AND (task_proofs.met, task_proofs.evidence, task_proofs.place, "
    "task_proofs.entry) IS NOT (known.met, known.evidence, known.place, known.entry)",
    f"{_PUSHED} INSERT INTO task_acceptance_criteria (id, task_id, n, text) "
    f"SELECT i.task_acceptance_criterion_id, i.task_id, NULL, i.text FROM item AS i WHERE {_UNKNOWN}",
    f"{_PUSHED} INSERT INTO task_proofs (id, task_acceptance_criterion_id, n, type, met, evidence, place, entry) "
    "SELECT i.proof_id, c.id, 1, 'PUSHBACK', i.met, i.evidence, i.place, i.entry "
    "FROM item AS i CROSS JOIN task_acceptance_criteria AS c ON c.id = i.task_acceptance_criterion_id",
)


def save_criteria(db: Connection, listed: list[tuple[str, list[dict]]], held: set[str]) -> None:
    """Make each Task's numbered criteria rows the ones its list holds. An item continues the row numbered `was`, its own
    `n` when it has no `was` and none when `was` is None; a row no item continues is removed. `held` names the Tasks
    stored before."""
    stored: dict[str, list[tuple[str, int]]] = defaultdict(list)
    if held:
        for task, row, n in db.exec_driver_sql(_HELD, {"tasks": json.dumps(sorted(held))}):
            stored[task].append((row, n))
    lost: list[str] = []
    moved: list[dict] = []
    for task, items in listed:
        numbers = {item.get("was", item["n"]): item["n"] for item in items}
        for row, n in stored.get(task, ()):
            if (now := numbers.get(n)) is None:
                lost.append(row)
            elif now != n:
                moved.append({"id": row, "n": now})
    if changed := lost + [each["id"] for each in moved]:
        db.exec_driver_sql(_TOUCH, {"criteria": json.dumps(changed)})
    if lost:
        db.exec_driver_sql(_DROP_WAITS, {"criteria": json.dumps(lost)})
        db.exec_driver_sql(_DROP, {"criteria": json.dumps(lost)})
    if moved:
        db.exec_driver_sql(_ASIDE, {"criteria": json.dumps([each["id"] for each in moved])})
        db.exec_driver_sql(_RENUMBER, moved)
    rows = []
    for task, items in listed:
        for item in items:
            whole = {**_DEFAULTS, **item}
            fields = [whole[name] for name in ("n", "text", "checked", "evidence", "proof", "machine", "event")]
            rows.append([task, *fields, str(uuid7()), str(uuid7())])
    if rows:
        bound = (json.dumps(rows),)
        for statement in _SAVE:
            db.exec_driver_sql(statement, bound)


def save_pushbacks(db: Connection, listed: list[tuple[str, list[dict]]], held: set[str]) -> None:
    """Make each Task's pushback rows the `pushback` entries its Start Criteria hold, each at its place."""
    rows = [
        [task, entry["id"], entry["subject"], bool(entry.get("met")), entry.get("evidence", ""), place, entry]
        + [str(uuid7()), str(uuid7())]
        for task, entries in listed
        for place, entry in enumerate(entries)
        if entry.get("kind") == CriteriaKind.PUSHBACK
    ]
    items = json.dumps(rows)
    if dropping := sorted(held.intersection(task for task, _ in listed)):
        db.exec_driver_sql(_DROP_PUSHBACKS, (items, json.dumps(dropping)))
    if rows:
        for statement in _SAVE_PUSHBACKS:
            db.exec_driver_sql(statement, (items,))


def save_waits(db: Connection, listed: list[tuple[str, list[tuple[str, int]]]], held: set[str]) -> None:
    """Link each Task's dependency to the criteria it waits for, each a `(target id, number)`, and no others. A need
    naming no criterion of a dependency links nothing. `held` names the Tasks stored before: a new one holds no link."""
    for task, needs in listed:
        if task in held:
            db.exec_driver_sql(_UNLINK, {"task": task})
        for target, n in needs:
            db.exec_driver_sql(_LINK, {"id": str(uuid7()), "task": task, "target": target, "n": n})
