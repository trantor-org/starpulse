//! The owner's kinds and types, each applied whole. A list is refused while an open task names a key it drops; a
//! dropped item keeps its row. They live with the Board's rules, since an open task is the Board's.

use rusqlite::OptionalExtension;
use serde::Deserialize;
use serde_json::{Value, json};
use starpulse_engine::refusal::Invalid;
use starpulse_engine::{Stop, Store, bound};
use uuid::Uuid;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Item {
    key: String,
    label: String,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Kind {
    key: String,
    label: String,
    path: Vec<String>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct PutTaskKinds {
    items: Vec<Kind>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct PutTaskTypes {
    items: Vec<Item>,
}

/// The table and task column one list is held in.
struct List {
    noun: &'static str,
    table: &'static str,
    column: &'static str,
}

const KINDS: List = List {
    noun: "kind",
    table: "task_kinds",
    column: "kind",
};
const TYPES: List = List {
    noun: "type",
    table: "task_types",
    column: "type",
};

impl List {
    /// Make `items` the list, answering its new version.
    fn put(&self, db: &dyn Store, items: &[(&str, &str)]) -> Result<i64, Stop> {
        let List {
            noun,
            table,
            column,
        } = self;
        // an empty `json_each` keeps nothing, so an empty list drops every key
        let keys = json!(items.iter().map(|(key, _)| key).collect::<Vec<_>>()).to_string();
        let held: Option<(String, String)> = db
            .query_row(
                &format!(
                    "SELECT t.\"key\", l.\"key\" FROM tasks t JOIN {table} l ON l.\"key\" = t.\"{column}\" \
                     WHERE t.archived_on IS NULL AND t.completed_on IS NULL AND l.retired = 0 \
                     AND l.\"key\" NOT IN (SELECT value FROM json_each(?1)) LIMIT 1"
                ),
                bound![keys],
                |row| Ok((row.get(0)?, row.get(1)?)),
            )
            .optional()?;
        if let Some((task, key)) = held {
            let error = format!("{task} names the {noun} {key}, which the list drops");
            return Err(Invalid::new("list_name_in_use", error).into());
        }
        let version: i64 = db.query_row(
            &format!("SELECT COALESCE(MAX(version), 0) + 1 FROM {table}"),
            bound![],
            |row| row.get(0),
        )?;
        db.execute(
            &format!("UPDATE {table} SET retired = 1, version = ?1"),
            bound![version],
        )?;
        for (position, (key, label)) in (0_i64..).zip(items) {
            db.execute(
                &format!(
                    "INSERT INTO {table} (id, \"key\", label, retired, position, version) \
                     VALUES (?1, ?2, ?3, 0, ?4, ?5) ON CONFLICT (\"key\") DO UPDATE \
                     SET label = excluded.label, retired = 0, position = excluded.position"
                ),
                bound![Uuid::now_v7().to_string(), *key, *label, position, version],
            )?;
        }
        Ok(version)
    }
}

impl PutTaskKinds {
    /// Make the kinds and their paths the list, answering its new version.
    ///
    /// # Errors
    /// When an open task names a kind the list drops, or the store refuses a statement.
    pub fn apply(&self, db: &dyn Store) -> Result<Value, Stop> {
        let items: Vec<(&str, &str)> = self
            .items
            .iter()
            .map(|kind| (kind.key.as_str(), kind.label.as_str()))
            .collect();
        let version = KINDS.put(db, &items)?;
        for kind in &self.items {
            db.execute(
                "DELETE FROM task_kind_paths WHERE kind_id = (SELECT id FROM task_kinds WHERE \"key\" = ?1)",
                bound![kind.key],
            )?;
            for (position, phase) in (0_i64..).zip(&kind.path) {
                db.execute(
                    "INSERT INTO task_kind_paths (id, kind_id, position, phase) \
                     SELECT ?4, id, ?2, ?3 FROM task_kinds WHERE \"key\" = ?1",
                    bound![kind.key, position, phase, Uuid::now_v7().to_string()],
                )?;
            }
        }
        Ok(json!(version))
    }
}

impl PutTaskTypes {
    /// Make the types the list, answering its new version.
    ///
    /// # Errors
    /// When an open task names a type the list drops, or the store refuses a statement.
    pub fn apply(&self, db: &dyn Store) -> Result<Value, Stop> {
        let items: Vec<(&str, &str)> = self
            .items
            .iter()
            .map(|item| (item.key.as_str(), item.label.as_str()))
            .collect();
        Ok(json!(TYPES.put(db, &items)?))
    }
}
