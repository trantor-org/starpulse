//! A task's criterion rows, their proofs and the waits linked to them: a criterion keeps its row, so its `id`, whatever
//! number it takes. The Python row writer (`readmodel/criterion_rows.py`) runs the same statements.

use serde_json::{Value, json};
use starpulse_contracts::task_values::{criteria_kind, proof_kind};
use uuid::Uuid;

use crate::board;
use crate::refusal::truthy;
use starpulse_engine::{Store, bound, to_text};

const CHANGED: &str = "(SELECT value FROM json_each(?1))";

/// The listed items, one row each, from the one JSON array bound: of two items a task numbers alike, the later one.
macro_rules! items {
    () => {
        "WITH item AS (SELECT max(key), value ->> 0 AS task_id, value ->> 1 AS n, value ->> 2 AS text, value ->> 3 AS met, \
         value ->> 4 AS evidence, upper(replace(value ->> 5, '-', '_')) AS type, value ->> 6 AS machine, \
         value ->> 7 AS event, value ->> 8 AS task_acceptance_criterion_id, value ->> 9 AS proof_id FROM json_each(?1) GROUP BY 2, 3)"
    };
}
macro_rules! numbered {
    () => {
        "FROM item AS i CROSS JOIN task_acceptance_criteria AS c ON c.task_id = i.task_id AND c.n = i.n"
    };
}
/// Each writes only what differs. The item's proof is its criterion's first; whether it is met is every proof's, so
/// only a `checked` that says otherwise than the proofs do restates them.
const SAVE: [&str; 4] = [
    concat!(
        items!(),
        " INSERT INTO task_acceptance_criteria (id, task_id, n, text) \
         SELECT task_acceptance_criterion_id, task_id, n, text FROM item WHERE true \
         ON CONFLICT (task_id, n) DO UPDATE SET text = excluded.text WHERE text IS NOT excluded.text"
    ),
    concat!(
        items!(),
        " INSERT INTO task_proofs (id, task_acceptance_criterion_id, n, type, met, evidence, machine, event) \
         SELECT i.proof_id, c.id, 1, i.type, i.met, i.evidence, i.machine, i.event ",
        numbered!(),
        " WHERE NOT EXISTS (SELECT 1 FROM task_proofs WHERE task_acceptance_criterion_id = c.id)"
    ),
    // the rows to restate are read first, so the update seeks them by id and never scans the proofs
    concat!(
        items!(),
        ", changed AS MATERIALIZED (SELECT p.id, i.type, i.evidence, i.machine, i.event ",
        numbered!(),
        " CROSS JOIN task_proofs AS p \
         ON p.id = (SELECT id FROM task_proofs WHERE task_acceptance_criterion_id = c.id ORDER BY n LIMIT 1) \
         WHERE (p.type, p.evidence, p.machine, p.event) IS NOT (i.type, i.evidence, i.machine, i.event)) \
         UPDATE task_proofs SET type = changed.type, evidence = changed.evidence, machine = changed.machine, \
         event = changed.event FROM changed WHERE task_proofs.id = changed.id"
    ),
    // read before any proof is restated, as the first one restated changes what the rest would read
    concat!(
        items!(),
        ", changed AS MATERIALIZED (SELECT c.id, i.met ",
        numbered!(),
        " WHERE i.met IS NOT (NOT EXISTS (SELECT 1 FROM task_proofs AS u WHERE u.task_acceptance_criterion_id = c.id AND NOT u.met))) \
         UPDATE task_proofs SET met = changed.met FROM changed \
         WHERE task_proofs.task_acceptance_criterion_id = changed.id AND task_proofs.met IS NOT changed.met"
    ),
];
/// A pushback is an unnumbered criterion with one `PUSHBACK` proof, known by its entry's id, so it keeps its row. The
/// listed ones come as `(task, entry id, text, met, evidence, place, entry, criterion id, proof id)`.
macro_rules! pushed {
    () => {
        "WITH item AS (SELECT value ->> 0 AS task_id, value ->> 1 AS entry_id, value ->> 2 AS text, \
         value ->> 3 AS met, value ->> 4 AS evidence, value ->> 5 AS place, value ->> 6 AS entry, \
         value ->> 7 AS task_acceptance_criterion_id, value ->> 8 AS proof_id FROM json_each(?1))"
    };
}
macro_rules! known {
    () => {
        "FROM item AS i CROSS JOIN task_acceptance_criteria AS c ON c.task_id = i.task_id AND c.n IS NULL \
         CROSS JOIN task_proofs AS p ON p.task_acceptance_criterion_id = c.id AND p.entry ->> '$.id' = i.entry_id"
    };
}
const DROP_PUSHBACKS: &str = concat!(
    pushed!(),
    " DELETE FROM task_acceptance_criteria WHERE task_id = ?2 AND n IS NULL AND id NOT IN (SELECT c.id ",
    known!(),
    ")"
);
const SAVE_PUSHBACKS: [&str; 4] = [
    concat!(
        pushed!(),
        ", known AS MATERIALIZED (SELECT c.id, i.text ",
        known!(),
        ") UPDATE task_acceptance_criteria SET text = known.text FROM known \
         WHERE task_acceptance_criteria.id = known.id AND task_acceptance_criteria.text IS NOT known.text"
    ),
    concat!(
        pushed!(),
        ", known AS MATERIALIZED (SELECT p.id, i.met, i.evidence, i.place, i.entry ",
        known!(),
        ") UPDATE task_proofs SET met = known.met, evidence = known.evidence, place = known.place, \
         entry = known.entry FROM known WHERE task_proofs.id = known.id \
         AND (task_proofs.met, task_proofs.evidence, task_proofs.place, task_proofs.entry) \
         IS NOT (known.met, known.evidence, known.place, known.entry)"
    ),
    concat!(
        pushed!(),
        " INSERT INTO task_acceptance_criteria (id, task_id, n, text) \
         SELECT i.task_acceptance_criterion_id, i.task_id, NULL, i.text FROM item AS i WHERE i.entry_id NOT IN (SELECT i.entry_id ",
        known!(),
        " WHERE c.task_id = i.task_id)"
    ),
    concat!(
        pushed!(),
        " INSERT INTO task_proofs (id, task_acceptance_criterion_id, n, type, met, evidence, place, entry) \
         SELECT i.proof_id, c.id, 1, 'PUSHBACK', i.met, i.evidence, i.place, i.entry \
         FROM item AS i CROSS JOIN task_acceptance_criteria AS c ON c.id = i.task_acceptance_criterion_id"
    ),
];

/// The number the item continues: its `was`, its own `n` when it has none, and none when `was` is null.
fn was(item: &Value) -> Option<i64> {
    item.get("was").unwrap_or(&item["n"]).as_i64()
}

/// Make the numbered criteria rows of the task `uuid` the ones `criteria` lists; a row no item continues is removed. A task
/// whose wait names a criterion that went or took another number moves on a version, so it reads as changed.
pub(crate) fn save_criteria(
    db: &dyn Store,
    uuid: &str,
    criteria: &[Value],
) -> rusqlite::Result<()> {
    let stored = db.query_map(
        "SELECT id, n FROM task_acceptance_criteria WHERE task_id = ?1 AND n IS NOT NULL",
        bound![uuid],
        |row| Ok((row.get::<String>(0)?, row.get::<i64>(1)?)),
    )?;
    let mut lost = Vec::new();
    let mut moved = Vec::new();
    for (id, n) in stored {
        let taken = criteria.iter().find(|item| was(item) == Some(n));
        match taken.and_then(|item| item["n"].as_i64()) {
            None => lost.push(id),
            Some(now) if now != n => moved.push((id, now)),
            Some(_) => {}
        }
    }
    let changed: Vec<&String> = lost.iter().chain(moved.iter().map(|(id, _)| id)).collect();
    if !changed.is_empty() {
        db.execute(
            &format!(
                "UPDATE tasks SET version = version + 1, seq = (SELECT max(seq) FROM tasks) + 1 WHERE id IN \
                 (SELECT d.task_id FROM task_wait_criteria w JOIN task_relations d ON d.id = w.task_wait_id \
                 WHERE w.task_acceptance_criterion_id IN {CHANGED})"
            ),
            bound![to_text(&changed)],
        )?;
    }
    if !lost.is_empty() {
        // a removed criterion takes every wait of its dependency with it: the task then waits on the whole of it
        db.execute(
            &format!(
                "DELETE FROM task_wait_criteria WHERE task_wait_id IN (SELECT task_wait_id FROM \
                 task_wait_criteria WHERE task_acceptance_criterion_id IN {CHANGED})"
            ),
            bound![to_text(&lost)],
        )?;
        db.execute(
            &format!("DELETE FROM task_acceptance_criteria WHERE id IN {CHANGED}"),
            bound![to_text(&lost)],
        )?;
    }
    if !moved.is_empty() {
        // moved rows go out of the way first, as two may swap numbers
        let ids: Vec<&String> = moved.iter().map(|(id, _)| id).collect();
        db.execute(
            &format!("UPDATE task_acceptance_criteria SET n = -n WHERE id IN {CHANGED}"),
            bound![to_text(&ids)],
        )?;
        for (id, now) in &moved {
            db.execute(
                "UPDATE task_acceptance_criteria SET n = ?2 WHERE id = ?1",
                bound![id, now],
            )?;
        }
    }
    let rows: Vec<(&str, &Value)> = criteria.iter().map(|item| (uuid, item)).collect();
    add_criteria(db, &rows)
}

/// Write each of `criteria`, a task's UUID and an item, over the row of its number and over that row's proofs.
pub(crate) fn add_criteria(db: &dyn Store, criteria: &[(&str, &Value)]) -> rusqlite::Result<()> {
    if criteria.is_empty() {
        return Ok(());
    }
    let rows: Vec<Value> = criteria
        .iter()
        .map(|(uuid, item)| {
            json!([
                uuid,
                item["n"],
                item["text"],
                truthy(&item["checked"]),
                item["evidence"].as_str().unwrap_or_default(),
                item["proof"].as_str().unwrap_or(proof_kind::WORD),
                item["machine"].as_str().unwrap_or_default(),
                item["event"].as_str().unwrap_or_default(),
                Uuid::now_v7().to_string(),
                Uuid::now_v7().to_string(),
            ])
        })
        .collect();
    let bound = to_text(&rows);
    for statement in SAVE {
        db.execute(statement, bound![bound.clone()])?;
    }
    Ok(())
}

/// Make the pushback rows of the task `uuid` the `pushback` entries the Start Criteria `held` hold, each at its place.
pub(crate) fn save_pushbacks(db: &dyn Store, uuid: &str, held: &Value) -> rusqlite::Result<()> {
    let rows: Vec<Value> = held
        .as_array()
        .into_iter()
        .flatten()
        .enumerate()
        .filter(|(_, entry)| entry["kind"] == criteria_kind::PUSHBACK)
        .map(|(place, entry)| {
            json!([
                uuid,
                entry["id"],
                entry["subject"],
                truthy(&entry["met"]),
                entry["evidence"].as_str().unwrap_or_default(),
                place,
                entry,
                Uuid::now_v7().to_string(),
                Uuid::now_v7().to_string(),
            ])
        })
        .collect();
    let items = to_text(&rows);
    db.execute(DROP_PUSHBACKS, bound![items.clone(), uuid])?;
    if !rows.is_empty() {
        for statement in SAVE_PUSHBACKS {
            db.execute(statement, bound![items.clone()])?;
        }
    }
    Ok(())
}

/// Link the dependencies of the task `uuid` to the criteria `needs` names as `TASK-N#K`, and to no others. A need naming
/// no criterion of a dependency links nothing. Only a task `held` before has links to drop.
pub(crate) fn save_waits(
    db: &dyn Store,
    uuid: &str,
    needs: &[String],
    held: bool,
) -> rusqlite::Result<()> {
    if held {
        db.execute(
            "DELETE FROM task_wait_criteria WHERE task_wait_id IN \
             (SELECT id FROM task_relations WHERE task_id = ?1)",
            bound![uuid],
        )?;
    }
    for need in needs {
        let (name, number) = need.split_once('#').unwrap_or((need, ""));
        let (Ok(number), Some(target)) = (number.parse::<i64>(), board::found(db, name)?) else {
            continue;
        };
        db.execute(
            "INSERT INTO task_wait_criteria (id, task_wait_id, task_acceptance_criterion_id) \
             SELECT ?1, d.id, c.id FROM task_relations d JOIN task_acceptance_criteria c \
             ON c.task_id = d.related_task_id AND c.n = ?4 \
             WHERE d.task_id = ?2 AND d.related_task_id = ?3 AND d.type = 'DEPENDS_ON_TASK' \
             ON CONFLICT (task_wait_id, task_acceptance_criterion_id) DO NOTHING",
            bound![Uuid::now_v7().to_string(), uuid, target, number],
        )?;
    }
    Ok(())
}
