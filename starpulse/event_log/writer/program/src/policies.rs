//! The named policies: a write is refused when its write rules do not load, and governs as soon as it commits.

use rusqlite::{OptionalExtension, Transaction, params};
use serde::Deserialize;
use serde_json::{Value, json};
use starpulse_engine::time::stored;
use uuid::Uuid;

use crate::events;
use crate::guard::Rules;
use crate::refusal::Invalid;
use crate::task_write::now;
use crate::writes::{Stop, to_text};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct PutPolicy {
    document: Value,
    /// The version's hash, of the document as the caller spells it.
    digest: String,
    states: Vec<StateRef>,
    by: String,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct StateRef {
    binding: String,
    end: String,
    machine_state_id: String,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct RetirePolicy {
    policy: String,
    by: String,
}

impl PutPolicy {
    /// Make the document the version of the policy it names, answering the policy's id.
    pub(crate) fn apply(&self, transaction: &Transaction) -> Result<Value, Stop> {
        let bindings = self.document["bindings"].as_array();
        if let Err(reason) = Rules::load(bindings.map_or(&[][..], Vec::as_slice)) {
            return Err(Invalid::new("binding_rule_unloadable", reason).into());
        }
        let name = self.document["name"]
            .as_str()
            .ok_or_else(|| Stop::Malformed("a policy has a name".to_owned()))?;
        let held: String = transaction.query_row(
            "INSERT INTO policies (id, name, hash, created_by, updated_by) VALUES (?1, ?2, ?3, ?4, ?4) \
             ON CONFLICT (name) DO UPDATE SET hash = excluded.hash, updated_by = excluded.updated_by RETURNING id",
            params![Uuid::now_v7().to_string(), name, self.digest, self.by],
            |row| row.get(0),
        )?;
        transaction.execute(
            "INSERT INTO policy_versions (id, policy_id, hash, document, created_on) VALUES (?1, ?2, ?3, ?4, ?5)",
            params![
                Uuid::now_v7().to_string(),
                held,
                self.digest,
                to_text(&self.document),
                stored(transaction, now())?
            ],
        )?;
        transaction.execute("DELETE FROM policy_states WHERE policy_id = ?1", [&held])?;
        for state in &self.states {
            transaction.execute(
                "INSERT INTO policy_states (id, policy_id, binding, \"end\", machine_state_id) \
                 VALUES (?1, ?2, ?3, ?4, ?5)",
                params![
                    Uuid::now_v7().to_string(),
                    held,
                    state.binding,
                    state.end,
                    state.machine_state_id
                ],
            )?;
        }
        changed(transaction)?;
        Ok(json!(held))
    }
}

impl RetirePolicy {
    /// Leave the policy with no governing version, answering whether it had one.
    pub(crate) fn apply(&self, transaction: &Transaction) -> Result<Value, Stop> {
        let found: Option<String> = transaction
            .query_row(
                "UPDATE policies SET hash = NULL, updated_by = ?2 WHERE name = ?1 AND hash IS NOT NULL RETURNING id",
                [&self.policy, &self.by],
                |row| row.get(0),
            )
            .optional()?;
        let Some(found) = found else {
            return Ok(Value::Bool(false));
        };
        transaction.execute("DELETE FROM policy_states WHERE policy_id = ?1", [&found])?;
        changed(transaction)?;
        Ok(Value::Bool(true))
    }
}

/// Queue the entry a running board follows the policies by.
fn changed(transaction: &Transaction) -> rusqlite::Result<bool> {
    let id = format!("policy:changes:{}", Uuid::now_v7().simple());
    events::queue(transaction, "policy:changes", &id, &json!({}))
}
