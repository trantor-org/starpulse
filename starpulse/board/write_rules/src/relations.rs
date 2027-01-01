//! The non-blocking relations of a task, `task_relations`: the task it follows and the task that caused it.

use starpulse_engine::{Stop, Store, bound};
use uuid::Uuid;

use crate::refusal::Invalid;

/// The relation type each row field of a related task is stored as.
pub(crate) const KINDS: [(&str, &str); 2] = [("follows", "FOLLOWS"), ("caused_by", "CAUSED_BY")];

/// The relation type the row field `name` is stored as, none for a field that is no relation.
pub(crate) fn kind_of(name: &str) -> Option<&'static str> {
    KINDS
        .iter()
        .find(|(field, _)| *field == name)
        .map(|(_, kind)| *kind)
}

/// Make the `kind` relation of the task `uuid` name `target`, a task's UUID, or none when it is none or empty. A changed
/// relation keeps its id.
pub(crate) fn relate(
    db: &dyn Store,
    uuid: &str,
    kind: &str,
    target: Option<&str>,
) -> Result<(), Stop> {
    let Some(target) = target.filter(|target| !target.is_empty()) else {
        db.execute(
            "DELETE FROM task_relations WHERE task_id = ?1 AND type = ?2",
            bound![uuid, kind],
        )?;
        return Ok(());
    };
    // an API write names the id; the board's own writers may still name the key
    let found = db.query_row(
        "SELECT coalesce((SELECT id FROM tasks WHERE id = ?1), (SELECT id FROM tasks WHERE \"key\" = ?1), '')",
        bound![target],
        |row| row.get::<String>(0),
    )?;
    if found.is_empty() || found == uuid {
        return Err(refused(format!(
            "no other task answers to the {target} a {kind} relation names"
        )));
    }
    let held = db.execute(
        "UPDATE task_relations SET related_task_id = ?3 WHERE task_id = ?1 AND type = ?2",
        bound![uuid, kind, found.as_str()],
    )?;
    if held == 0 {
        db.execute(
            "INSERT INTO task_relations (id, task_id, related_task_id, type) VALUES (?4, ?1, ?3, ?2)",
            bound![uuid, kind, found, Uuid::now_v7().to_string()],
        )?;
    }
    Ok(())
}

fn refused(message: String) -> Stop {
    Invalid::new("edit_refused", message).into()
}
