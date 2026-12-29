//! A task's criterion rows and the waits linked to them: a criterion keeps its row, so its `id`, whatever number it
//! takes. The Python row writer (`readmodel/criterion_rows.py`) runs the same statements.

use serde_json::Value;
use starpulse_contracts::task_values::proof_kind;
use uuid::Uuid;

use crate::board;
use crate::refusal::truthy;
use starpulse_engine::{Store, bound, to_text};

const CHANGED: &str = "(SELECT value FROM json_each(?1))";

/// The number the item continues: its `was`, its own `n` when it has none, and none when `was` is null.
fn was(item: &Value) -> Option<i64> {
    item.get("was").unwrap_or(&item["n"]).as_i64()
}

/// Make the criteria rows of the task `uuid` the ones `criteria` lists; a row no item continues is removed. A task
/// whose wait names a criterion that went or took another number moves on a version, so it reads as changed.
pub(crate) fn save_criteria(
    db: &dyn Store,
    uuid: &str,
    criteria: &[Value],
) -> rusqlite::Result<()> {
    let stored = db.query_map(
        "SELECT id, kind, n FROM task_criteria WHERE task_id = ?1",
        bound![uuid],
        |row| {
            Ok((
                row.get::<String>(0)?,
                row.get::<String>(1)?,
                row.get::<i64>(2)?,
            ))
        },
    )?;
    let mut lost = Vec::new();
    let mut moved = Vec::new();
    for (id, kind, n) in stored {
        let taken = criteria
            .iter()
            .find(|item| item["kind"] == kind.as_str() && was(item) == Some(n));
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
                 (SELECT d.task_id FROM task_wait_criteria w JOIN task_waits d ON d.id = w.task_wait_id \
                 WHERE w.task_criterion_id IN {CHANGED})"
            ),
            bound![to_text(&changed)],
        )?;
    }
    if !lost.is_empty() {
        // a removed criterion takes every wait of its dependency with it: the task then waits on the whole of it
        db.execute(
            &format!(
                "DELETE FROM task_wait_criteria WHERE task_wait_id IN (SELECT task_wait_id FROM \
                 task_wait_criteria WHERE task_criterion_id IN {CHANGED})"
            ),
            bound![to_text(&lost)],
        )?;
        db.execute(
            &format!("DELETE FROM task_criteria WHERE id IN {CHANGED}"),
            bound![to_text(&lost)],
        )?;
    }
    if !moved.is_empty() {
        // moved rows go out of the way first, as two may swap numbers
        let ids: Vec<&String> = moved.iter().map(|(id, _)| id).collect();
        db.execute(
            &format!("UPDATE task_criteria SET n = -n WHERE id IN {CHANGED}"),
            bound![to_text(&ids)],
        )?;
        for (id, now) in &moved {
            db.execute(
                "UPDATE task_criteria SET n = ?2 WHERE id = ?1",
                bound![id, now],
            )?;
        }
    }
    let rows: Vec<(&str, &Value)> = criteria.iter().map(|item| (uuid, item)).collect();
    add_criteria(db, &rows)
}

/// Write each of `criteria`, a task's UUID and an item, over the row of its number, in as few statements as take them.
pub(crate) fn add_criteria(db: &dyn Store, criteria: &[(&str, &Value)]) -> rusqlite::Result<()> {
    // a statement binds at most 32,766 values
    for some in criteria.chunks(1000) {
        let mut values = Vec::new();
        for (uuid, item) in some {
            values.extend_from_slice(bound![
                (*uuid),
                item["kind"].as_str().map(str::to_owned),
                item["n"].as_i64(),
                item["text"].as_str().map(str::to_owned),
                truthy(&item["checked"]),
                item["evidence"].as_str().unwrap_or_default(),
                Uuid::now_v7().to_string(),
                item["proof"].as_str().unwrap_or(proof_kind::WORD),
                item["machine"].as_str().unwrap_or_default(),
                item["event"].as_str().unwrap_or_default(),
            ]);
        }
        let marks = vec!["(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"; some.len()].join(", ");
        db.execute(
            &format!(
                "INSERT INTO task_criteria (task_id, kind, n, text, checked, evidence, id, proof, machine, event) \
                 VALUES {marks} ON CONFLICT (task_id, kind, n) DO UPDATE SET text = excluded.text, \
                 checked = excluded.checked, evidence = excluded.evidence, proof = excluded.proof, \
                 machine = excluded.machine, event = excluded.event"
            ),
            &values,
        )?;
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
             (SELECT id FROM task_waits WHERE task_id = ?1)",
            bound![uuid],
        )?;
    }
    for need in needs {
        let (name, number) = need.split_once('#').unwrap_or((need, ""));
        let (Ok(number), Some(target)) = (number.parse::<i64>(), board::found(db, name)?) else {
            continue;
        };
        db.execute(
            "INSERT INTO task_wait_criteria (id, task_wait_id, task_criterion_id) \
             SELECT ?1, d.id, c.id FROM task_waits d JOIN task_criteria c \
             ON c.task_id = d.depends_on_task_id AND c.kind = 'ac' AND c.n = ?4 \
             WHERE d.task_id = ?2 AND d.depends_on_task_id = ?3 \
             ON CONFLICT (task_wait_id, task_criterion_id) DO NOTHING",
            bound![Uuid::now_v7().to_string(), uuid, target, number],
        )?;
    }
    Ok(())
}
