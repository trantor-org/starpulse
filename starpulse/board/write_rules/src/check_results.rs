//! What a policy command printed, one row per run and pull request, written before it runs and again after.

use serde::Deserialize;
use serde_json::{Value, json};
use starpulse_engine::time::stored;
use starpulse_engine::{Stop, Store, bound, outbox};

use crate::create::policies_on;
use crate::task_write::now;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct CheckResultRow {
    id: String,
    task_id: String,
    /// The pull request it is for, by (repository, number); None where none was bound.
    pull: Option<(String, i64)>,
    name: String,
    /// `PASS`, `FAIL` or `ERROR`.
    verdict: String,
    head_sha: Option<String>,
    details: Option<String>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct KeepCheckResults {
    rows: Vec<CheckResultRow>,
    /// Rows written before the run for a pull request the result turned out not to be for.
    dropped: Vec<String>,
    /// The policy actions behind a recorded result; none while the run has yet to report.
    depth: Option<u64>,
}

impl KeepCheckResults {
    /// Write each row under its id, replacing what it said, and delete the `dropped` ones. A recorded result raises,
    /// while a policy is on, the moment its task's policies are judged again on.
    ///
    /// # Errors
    /// When the store refuses a statement.
    pub fn apply(&self, db: &dyn Store) -> Result<Value, Stop> {
        let at = stored(db, now())?;
        for id in &self.dropped {
            db.execute("DELETE FROM check_results WHERE id = ?1", bound![id])?;
        }
        for row in &self.rows {
            let repo = row.pull.as_ref().map(|pull| pull.0.clone());
            let number = row.pull.as_ref().map(|pull| pull.1);
            db.execute(
                "INSERT INTO check_results \
                 (id, task_id, pull_request_id, name, verdict, head_sha, details, recorded_on) \
                 VALUES (?1, ?2, (SELECT id FROM pull_requests WHERE repo = ?3 AND number = ?4), ?5, ?6, ?7, ?8, ?9) \
                 ON CONFLICT (id) DO UPDATE SET pull_request_id = excluded.pull_request_id, verdict = excluded.verdict, \
                 head_sha = excluded.head_sha, details = excluded.details, recorded_on = excluded.recorded_on",
                bound![
                    row.id,
                    row.task_id,
                    repo,
                    number,
                    row.name,
                    row.verdict,
                    row.head_sha,
                    row.details,
                    at
                ],
            )?;
        }
        self.raise(db)?;
        Ok(Value::Null)
    }

    /// Queue the moment of the result the rows record, which are all of one task and name.
    fn raise(&self, db: &dyn Store) -> Result<(), Stop> {
        let (Some(depth), Some(row)) = (self.depth, self.rows.first()) else {
            return Ok(());
        };
        if !policies_on(db)? {
            return Ok(());
        }
        let version: i64 = db.query_row(
            "SELECT version FROM tasks WHERE id = ?1",
            bound![row.task_id],
            |held| held.get(0),
        )?;
        let fields = json!({
            "task": row.task_id,
            "type": "CheckResultRecorded",
            "payload": { "name": row.name },
            "version": version,
            "depth": depth,
        });
        outbox::queue(
            db,
            "task:moments",
            &format!("moment:check:{}", row.id),
            &fields,
        )?;
        Ok(())
    }
}
