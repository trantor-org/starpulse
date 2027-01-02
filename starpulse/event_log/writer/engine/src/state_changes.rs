//! The history of a task's state: one `task_state_changes` row per transition, freeze, unfreeze, ask, answer, archive
//! and unarchive, appended in the write's transaction from the task's row before the write and after it. A writer of a
//! task row takes its `standing`, writes, then `record`s.

use rusqlite::{OptionalExtension, Result};
use serde::{Deserialize, Serialize};
use serde_json::Value as Json;
use uuid::Uuid;

use crate::bound;
use crate::refusal::truthy;
use crate::store::{Store, Value};
use crate::values::state_change;

/// What a task's row holds of its state.
#[derive(Default, Serialize, Deserialize)]
pub struct Standing {
    /// The position the row is folded to, which a write that changes it moves.
    seq: i64,
    state: Option<String>,
    frozen: Json,
    ask: Json,
    stuck: Json,
    start_criteria: Json,
    updated_on: String,
}

impl Standing {
    /// The ask put to the operator: a stuck mark's, else the one raised.
    fn pending(&self) -> &Json {
        if truthy(&self.stuck) {
            &self.stuck["ask"]
        } else {
            &self.ask
        }
    }

    fn answers(&self) -> impl Iterator<Item = &Json> {
        let entries = self.start_criteria.as_array().into_iter().flatten();
        entries.filter(|each| each["kind"] == "operator_answer" && truthy(&each["met"]))
    }
}

/// The standing of the task `uuid`; none for a task with no row.
///
/// # Errors
/// When the store cannot be read.
pub fn standing(db: &dyn Store, uuid: &str) -> Result<Option<Standing>> {
    db.query_row(
        "SELECT seq, (SELECT state_id FROM task_lanes WHERE task_id = tasks.id), frozen, ask, stuck, start_criteria, \
         updated_on FROM tasks WHERE id = ?1",
        bound![uuid],
        |row| {
            let document = |at| -> Result<Json> {
                let text: Option<String> = row.get(at)?;
                Ok(text
                    .and_then(|text| serde_json::from_str(&text).ok())
                    .unwrap_or(Json::Null))
            };
            Ok(Standing {
                seq: row.get(0)?,
                state: row.get(1)?,
                frozen: document(2)?,
                ask: document(3)?,
                stuck: document(4)?,
                start_criteria: document(5)?,
                updated_on: row.get(6)?,
            })
        },
    )
    .optional()
}

/// The paragraph the operator reads of `ask`, empty for none: `contracts.tasks.operator_ask.render`.
#[must_use]
pub fn rendered(ask: &Json) -> String {
    if !truthy(ask) {
        return String::new();
    }
    let text = |key: &str| ask[key].as_str().unwrap_or_default();
    let options: Vec<&str> = ask["options"]
        .as_array()
        .into_iter()
        .flatten()
        .filter_map(Json::as_str)
        .collect();
    format!(
        "{}. Blocker: {}. Options: {}. {}",
        text("happened").trim_end_matches(['.', ' ']),
        text("blocker").trim_end_matches(['.', ' ']),
        options.join("; "),
        text("question")
    )
}

/// The rows a write from `was` to `now` appends, each its type, the state entered and the reason. Only a freeze, an ask
/// and an answer have one. An import records a past it did not see, so it is no change.
fn changes(
    was: &Standing,
    now: &Standing,
    events: &[&str],
) -> Vec<(&'static str, Option<String>, Option<String>)> {
    let mut changes = Vec::new();
    if events.contains(&"TaskImported") {
        return changes;
    }
    let said = |text: &Json| {
        text.as_str()
            .filter(|text| !text.is_empty())
            .map(str::to_owned)
    };
    for answer in now
        .answers()
        .filter(|answer| was.answers().all(|held| held != *answer))
    {
        changes.push((state_change::ANSWER, None, said(&answer["words"])));
    }
    if was.frozen != now.frozen {
        if truthy(&was.frozen) {
            changes.push((state_change::UNFREEZE, None, None));
        }
        if truthy(&now.frozen) {
            changes.push((state_change::FREEZE, None, said(&now.frozen["reason"])));
        }
    }
    if truthy(now.pending()) && was.pending() != now.pending() {
        changes.push((state_change::ASK, None, Some(rendered(now.pending()))));
    }
    let entered = now.state.clone().filter(|_| was.state != now.state);
    if events.contains(&"Archived") {
        changes.push((state_change::ARCHIVE, entered, None));
    } else if events.contains(&"Rehydrated") {
        changes.push((state_change::UNARCHIVE, entered, None));
    } else if entered.is_some() {
        changes.push((state_change::TRANSITION, entered, None));
    }
    changes
}

/// The id of the session row of the writer `by` (`<harness>:<session>`), none for a writer that is no session's.
fn session_of(db: &dyn Store, by: &str) -> Result<Option<String>> {
    let Some((harness, session)) = by.split_once(':') else {
        return Ok(None);
    };
    let found = |sql: &str| {
        db.query_row(sql, bound![harness, session], |row| row.get(0))
            .optional()
    };
    Ok(
        match found("SELECT id FROM session_tasks WHERE harness = ?1 AND session = ?2")? {
            Some(row) => Some(row),
            // the harness's own id of a session whose row names the issued one
            None => found(
                "SELECT id FROM session_tasks WHERE harness = ?1 AND harness_ids IS NOT NULL \
                 AND EXISTS (SELECT 1 FROM json_each(harness_ids) WHERE value = ?2)",
            )?,
        },
    )
}

/// Append the rows of the write that took the task `uuid` from `before` (none: it filed the task) to its stored row, as
/// `actor` and the writer `by` made it, raising `events`.
///
/// # Errors
/// When the store refuses a statement.
pub fn record(
    db: &dyn Store,
    uuid: &str,
    before: Option<&Standing>,
    (actor, by): (&str, &str),
    events: &[&str],
) -> Result<()> {
    let Some(now) = standing(db, uuid)? else {
        return Ok(());
    };
    let filed = Standing::default();
    let was = before.unwrap_or(&filed);
    if now.seq == was.seq {
        return Ok(());
    }
    let changes = changes(was, &now, events);
    if changes.is_empty() {
        return Ok(());
    }
    let session = session_of(db, by)?;
    let text = |value: &Option<String>| value.clone().map_or(Value::Null, Value::Text);
    for (kind, entered, reason) in changes {
        db.execute(
            "INSERT INTO task_state_changes \
             (id, task_id, \"type\", from_state_id, to_state_id, session_id, actor, reason, created_on) \
             VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9)",
            &[
                Value::Text(Uuid::now_v7().to_string()),
                Value::Text(uuid.to_owned()),
                Value::Text(kind.to_owned()),
                text(&was.state),
                text(&entered),
                text(&session),
                Value::Text(actor.to_owned()),
                text(&reason),
                Value::Text(now.updated_on.clone()),
            ],
        )?;
    }
    Ok(())
}
