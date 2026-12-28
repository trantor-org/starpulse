//! The named policies: a write is refused when its write rules do not load, and governs as soon as it commits.

use rusqlite::OptionalExtension;
use serde::Deserialize;
use serde_json::{Value, json};
use starpulse_engine::refusal::Invalid;
use starpulse_engine::time::stored;
use starpulse_engine::{Stop, Store, bound, outbox, to_text};
use uuid::Uuid;

use crate::guard::Rules;
use crate::task_write::now;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct PutPolicy {
    pub(crate) document: Value,
    /// The version's hash, of the document as the caller spells it.
    pub(crate) digest: String,
    pub(crate) states: Vec<StateRef>,
    pub(crate) by: String,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct StateRef {
    pub(crate) binding: String,
    pub(crate) end: String,
    pub(crate) machine_state_id: String,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct RetirePolicy {
    pub(crate) policy: String,
    pub(crate) by: String,
    pub(crate) reason: Option<String>,
}

impl PutPolicy {
    /// Make the document the version of the policy it names, answering the policy's id.
    ///
    /// # Errors
    /// When the write rules do not load, or the store refuses a statement.
    pub fn apply(&self, db: &dyn Store) -> Result<Value, Stop> {
        let bindings = self.document["bindings"].as_array();
        if let Err(reason) = Rules::load(bindings.map_or(&[][..], Vec::as_slice)) {
            return Err(Invalid::new("binding_rule_unloadable", reason).into());
        }
        let name = self.document["name"]
            .as_str()
            .ok_or_else(|| Stop::Malformed("a policy has a name".to_owned()))?;
        let held: String = db.query_row(
            "INSERT INTO policies (id, name, hash, created_by, updated_by) VALUES (?1, ?2, ?3, ?4, ?4) \
             ON CONFLICT (name) DO UPDATE SET hash = excluded.hash, updated_by = excluded.updated_by, \
             archive_reason = NULL RETURNING id",
            bound![Uuid::now_v7().to_string(), name, self.digest, self.by],
            |row| row.get(0),
        )?;
        db.execute(
            "INSERT INTO policy_versions (id, policy_id, hash, document, created_on) VALUES (?1, ?2, ?3, ?4, ?5)",
            bound![
                Uuid::now_v7().to_string(),
                held,
                self.digest,
                to_text(&self.document),
                stored(db, now())?
            ],
        )?;
        db.execute(
            "DELETE FROM policy_states WHERE policy_id = ?1",
            bound![held],
        )?;
        for state in &self.states {
            db.execute(
                "INSERT INTO policy_states (id, policy_id, binding, \"end\", machine_state_id) \
                 VALUES (?1, ?2, ?3, ?4, ?5)",
                bound![
                    Uuid::now_v7().to_string(),
                    held,
                    state.binding,
                    state.end,
                    state.machine_state_id
                ],
            )?;
        }
        changed(db)?;
        Ok(json!(held))
    }
}

impl RetirePolicy {
    /// Leave the policy with no governing version, answering whether it had one.
    ///
    /// # Errors
    /// When the store refuses a statement.
    pub fn apply(&self, db: &dyn Store) -> Result<Value, Stop> {
        let found: Option<String> = db
            .query_row(
                "UPDATE policies SET hash = NULL, updated_by = ?2, archive_reason = ?3 \
                 WHERE name = ?1 AND hash IS NOT NULL RETURNING id",
                bound![self.policy, self.by, self.reason],
                |row| row.get(0),
            )
            .optional()?;
        let Some(found) = found else {
            return Ok(Value::Bool(false));
        };
        db.execute(
            "DELETE FROM policy_states WHERE policy_id = ?1",
            bound![found],
        )?;
        changed(db)?;
        Ok(Value::Bool(true))
    }
}

/// Queue the entry a running board follows the policies by.
fn changed(db: &dyn Store) -> rusqlite::Result<bool> {
    let id = format!("policy:changes:{}", Uuid::now_v7().simple());
    outbox::queue(db, "policy:changes", &id, &json!({}))
}
