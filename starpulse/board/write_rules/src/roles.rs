//! The owner's role list, applied whole. A list is refused while a live state, an open task or a policy names a role it drops;
//! a dropped role keeps its row. These rules live with the Board's, since an open task is the Board's.

use rusqlite::OptionalExtension;
use serde::Deserialize;
use serde_json::{Value, json};
use starpulse_engine::refusal::Invalid;
use starpulse_engine::{Stop, Store, bound, to_text};
use uuid::Uuid;

use crate::board::END_STATE_IDS;

/// One role the list `?1` drops, with what names it: a state an active machine version declares it on, else a task
/// neither archived nor ended that stands, on its lane or a phase, in a state with it, else a governing policy whose
/// `roles` names it.
const NAMED: &str = "WITH dropped AS (SELECT \"key\" AS role FROM roles WHERE NOT retired \
    AND \"key\" NOT IN (SELECT value FROM json_each(?1))) \
    SELECT d.role, 'state', m.name || ' ' || j.key FROM dropped d, machines m \
    JOIN machine_active a ON a.machine_id = m.id JOIN machine_versions v ON v.id = a.machine_version_id, \
    json_each(v.document, '$.states') j WHERE json_extract(j.value, '$.role') = d.role \
    UNION ALL SELECT d.role, 'open task', t.\"key\" FROM dropped d, tasks t WHERE t.archived_on IS NULL \
    AND NOT coalesce((SELECT state_id FROM task_lanes WHERE task_id = t.id) IN ({ENDS}), 0) \
    AND EXISTS (SELECT 1 FROM machine_states s WHERE s.role = d.role \
    AND s.id IN (SELECT state_id FROM machine_tasks WHERE task_id = t.id)) \
    UNION ALL SELECT d.role, 'policy', p.name FROM dropped d, policies p JOIN policy_versions v \
    ON v.policy_id = p.id AND v.hash = p.hash, json_each(v.document, '$.roles') r WHERE r.value = d.role LIMIT 1";

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct PutRoles {
    items: Vec<Item>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Item {
    key: String,
    label: String,
}

impl PutRoles {
    /// Make the items the role list, answering its new version.
    ///
    /// # Errors
    /// When the list drops a role a live state or an open task names, or the store refuses a statement.
    pub fn apply(&self, db: &dyn Store) -> Result<Value, Stop> {
        let listed = to_text(&json!(
            self.items.iter().map(|item| &item.key).collect::<Vec<_>>()
        ));
        let named: Option<(String, String, String)> = db
            .query_row(
                &NAMED.replace("{ENDS}", END_STATE_IDS),
                bound![listed],
                |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?)),
            )
            .optional()?;
        if let Some((role, noun, name)) = named {
            let error = format!("the role {role} is named by the {noun} {name}");
            return Err(Invalid::new("role_in_use", error).into());
        }
        let version: i64 = db.query_row(
            "SELECT coalesce(max(version), 0) + 1 FROM roles",
            bound![],
            |row| row.get(0),
        )?;
        db.execute(
            "UPDATE roles SET retired = 1, version = ?1",
            bound![version],
        )?;
        for (position, item) in (0_i64..).zip(&self.items) {
            db.execute(
                "INSERT INTO roles (id, \"key\", label, retired, position, version) \
                 VALUES (?1, ?2, ?3, 0, ?4, ?5) ON CONFLICT (\"key\") DO UPDATE \
                 SET label = excluded.label, retired = 0, position = excluded.position",
                bound![
                    Uuid::now_v7().to_string(),
                    item.key.as_str(),
                    item.label.as_str(),
                    position,
                    version
                ],
            )?;
        }
        Ok(json!(version))
    }
}
