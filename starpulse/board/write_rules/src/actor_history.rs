//! What the task actor did: one row per action, closed once, a failed one raising the moment a rule reacts to.

use rusqlite::OptionalExtension;
use serde::Deserialize;
use serde_json::{Value, json};
use starpulse_engine::time::stored;
use starpulse_engine::values::action_outcome::{FAILED, WAITING};
use starpulse_engine::{Stop, Store, bound, outbox};
use uuid::Uuid;

use crate::task_write::now;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct OpenRun {
    /// Names the moment, policy and binding: one run, however often the moment is handed.
    key: String,
    task_id: Option<String>,
    policy: String,
    /// The hash of the policy version the action runs under.
    version: String,
    rule: String,
    kind: String,
    /// The policy actions that led to the moment a failure of this run raises.
    depth: u32,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct CloseRuns {
    ids: Vec<String>,
    /// `DONE` or `FAILED`.
    outcome: String,
    reason: Option<String>,
}

/// Take back a run still waiting, which has nothing to record: an ended one stays.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct DiscardRun {
    id: String,
}

impl DiscardRun {
    /// Delete the run if it still waits.
    ///
    /// # Errors
    /// When the store refuses a statement.
    pub fn apply(&self, db: &dyn Store) -> Result<Value, Stop> {
        db.execute(
            &format!("DELETE FROM actor_history WHERE id = ?1 AND outcome = '{WAITING}'"),
            bound![self.id],
        )?;
        Ok(Value::Null)
    }
}

/// A failure no action of a policy made: kept already failed, of no policy, raising the same moment.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct KeepFailedRun {
    /// Names the failure: one run, however often the write is sent.
    key: String,
    /// The task's key.
    task: String,
    kind: String,
    reason: String,
}

impl KeepFailedRun {
    /// Keep the entry of `key` and queue its task's moment; a task no row holds gets an entry of no task.
    ///
    /// # Errors
    /// When the store refuses a statement.
    pub fn apply(&self, db: &dyn Store) -> Result<Value, Stop> {
        let at = stored(db, now())?;
        let id = Uuid::now_v7().to_string();
        let kept: Option<Option<String>> = db
            .query_row(
                &format!(
                    "INSERT OR IGNORE INTO actor_history \
                     (id, key, task_id, kind, outcome, reason, depth, started_on, ended_on) \
                     VALUES (?1, ?2, (SELECT id FROM tasks WHERE key = ?3), ?4, '{FAILED}', ?5, 0, ?6, ?6) \
                     RETURNING task_id"
                ),
                bound![id, self.key, self.task, self.kind, self.reason, at],
                |row| row.get(0),
            )
            .optional()?;
        if let Some(task_id) = kept {
            let run = Closed {
                task_id,
                policy: None,
                rule: None,
                kind: self.kind.clone(),
                depth: 0,
            };
            failed(db, &id, &run, Some(&self.reason))?;
        }
        Ok(Value::Null)
    }
}

/// A run as closing it reads it back.
struct Closed {
    task_id: Option<String>,
    policy: Option<String>,
    rule: Option<String>,
    kind: String,
    depth: u32,
}

impl OpenRun {
    /// Keep the entry of `key` waiting and answer its id; null when it already ended, so its action is not taken again.
    /// Its policy version is the count of the writes of its policy up to the last one of that hash.
    ///
    /// # Errors
    /// When the store refuses a statement.
    pub fn apply(&self, db: &dyn Store) -> Result<Value, Stop> {
        let held: Option<(String, String)> = db
            .query_row(
                "SELECT id, outcome FROM actor_history WHERE key = ?1",
                bound![self.key],
                |row| Ok((row.get(0)?, row.get(1)?)),
            )
            .optional()?;
        if let Some((id, outcome)) = held {
            return Ok(if outcome == WAITING {
                json!(id)
            } else {
                Value::Null
            });
        }
        let id = Uuid::now_v7().to_string();
        db.execute(
            &format!(
                "INSERT INTO actor_history \
                 (id, key, task_id, policy, policy_version, rule, kind, outcome, depth, started_on) \
                 VALUES (?1, ?2, ?3, ?4, \
                 (SELECT count(*) FROM policies p JOIN policy_versions v ON v.policy_id = p.id WHERE p.name = ?4 \
                  AND v.id <= (SELECT max(w.id) FROM policy_versions w WHERE w.policy_id = p.id AND w.hash = ?5)), \
                 ?6, ?7, '{WAITING}', ?8, ?9)"
            ),
            bound![
                id,
                self.key,
                self.task_id,
                self.policy,
                self.version,
                self.rule,
                self.kind,
                self.depth,
                stored(db, now())?
            ],
        )?;
        Ok(json!(id))
    }
}

impl CloseRuns {
    /// End each of the runs still waiting, answering the policy, rule and kind of each ended. A failed one of a task
    /// queues the task's moment in the same transaction.
    ///
    /// # Errors
    /// When the store refuses a statement.
    pub fn apply(&self, db: &dyn Store) -> Result<Value, Stop> {
        let ended = stored(db, now())?;
        let mut closed = Vec::new();
        for id in &self.ids {
            let found = db
                .query_row(
                    &format!(
                        "UPDATE actor_history SET outcome = ?2, reason = ?3, ended_on = ?4 \
                         WHERE id = ?1 AND outcome = '{WAITING}' RETURNING task_id, policy, rule, kind, depth"
                    ),
                    bound![id, self.outcome, self.reason, ended],
                    |row| {
                        Ok(Closed {
                            task_id: row.get(0)?,
                            policy: row.get(1)?,
                            rule: row.get(2)?,
                            kind: row.get(3)?,
                            depth: row.get(4)?,
                        })
                    },
                )
                .optional()?;
            let Some(run) = found else {
                continue;
            };
            if self.outcome == FAILED {
                failed(db, id, &run, self.reason.as_deref())?;
            }
            closed.push(json!({ "policy": run.policy, "rule": run.rule, "kind": run.kind }));
        }
        Ok(Value::Array(closed))
    }
}

/// Queue the moment a failed entry of a task raises; an entry of no task has none to raise.
fn failed(db: &dyn Store, id: &str, run: &Closed, reason: Option<&str>) -> Result<(), Stop> {
    let Some(task) = &run.task_id else {
        return Ok(());
    };
    let version: i64 = db.query_row(
        "SELECT version FROM tasks WHERE id = ?1",
        bound![task],
        |row| row.get(0),
    )?;
    let fields = json!({
        "task": task,
        "type": "ActionFailed",
        "payload": {
            "kind": run.kind,
            "policy": run.policy,
            "rule": run.rule,
            "run": id,
            "reason": reason,
        },
        "version": version,
        "depth": run.depth,
    });
    outbox::queue(db, "task:moments", &format!("moment:run:{id}"), &fields)?;
    Ok(())
}
