//! A task's workspace record: one row, kept until its removal is stamped on it.

use serde::Deserialize;
use serde_json::{Value, json};
use starpulse_engine::time::stored;
use starpulse_engine::{Stop, Store, bound};
use uuid::Uuid;

use crate::task_write::now;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct KeepWorkspace {
    task_id: String,
    /// `harness` or `commands`: the kind `none` keeps no record.
    kind: String,
    folder: String,
    /// The folder of the record this one replaces, as when a session's machine lacks it.
    replaces: Option<String>,
    /// The `[harness, name]` of the account whose machine the `make` command ran on; None for this one.
    made_by: Option<(String, String)>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct EndWorkspace {
    task_id: String,
}

impl KeepWorkspace {
    /// Keep the workspace just made. A task's workspace that is not removed stays as it is, unless its folder is the
    /// one `replaces` names, which `earlier` then lists; a removed one is replaced, with nothing earlier. `made_by`
    /// gathers each machine the workspace was made on.
    ///
    /// # Errors
    /// When the store refuses a statement.
    pub fn apply(&self, db: &dyn Store) -> Result<Value, Stop> {
        let made = stored(db, now())?;
        db.execute(
            "INSERT INTO workspaces (id, task_id, kind, folder, made_on, ready_on, made_by) \
             VALUES (?1, ?2, ?3, ?4, ?5, ?5, ?7) \
             ON CONFLICT (task_id) DO UPDATE SET kind = excluded.kind, folder = excluded.folder, \
             made_on = excluded.made_on, ready_on = excluded.ready_on, removed_on = NULL, \
             earlier = CASE WHEN workspaces.removed_on IS NULL \
             THEN json_insert(COALESCE(workspaces.earlier, '[]'), '$[#]', workspaces.folder) END, \
             made_by = CASE WHEN workspaces.removed_on IS NULL \
             THEN json_insert(COALESCE(workspaces.made_by, '[]'), '$[#]', json_extract(excluded.made_by, '$[0]')) \
             ELSE excluded.made_by END \
             WHERE workspaces.removed_on IS NOT NULL OR workspaces.folder = ?6",
            bound![
                Uuid::now_v7().to_string(),
                self.task_id,
                self.kind,
                self.folder,
                made,
                self.replaces,
                json!([self.made_by]).to_string()
            ],
        )?;
        Ok(Value::Null)
    }
}

impl EndWorkspace {
    /// Stamp the removal of the task's workspace.
    ///
    /// # Errors
    /// When the store refuses a statement.
    pub fn apply(&self, db: &dyn Store) -> Result<Value, Stop> {
        let removed = stored(db, now())?;
        db.execute(
            "UPDATE workspaces SET removed_on = ?2 WHERE task_id = ?1 AND removed_on IS NULL",
            bound![self.task_id, removed],
        )?;
        Ok(Value::Null)
    }
}
