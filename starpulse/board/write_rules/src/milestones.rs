//! The milestone rows: a create draws the next key and appends its opened event with the row, and a change swaps the
//! row by the version it was read at.

use rusqlite::types::Value as Sql;
use rusqlite::{OptionalExtension, Transaction};
use serde::Deserialize;
use serde_json::{Map, Value, json};
use starpulse_engine::time::stored;

use crate::board::END_STATE_IDS;
use crate::event_log::EventLog;
use crate::listed::{self, Parent};
use crate::refusal::Invalid;
use crate::task_write::now;
use starpulse_engine::{Stop, Store, bound, to_text};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct CreateMilestone {
    uuid: String,
    title: String,
    outcome: String,
    description: String,
    retro: String,
    adrs: Vec<String>,
    at: f64,
    by: String,
    /// The opened event, none while no log is attached; the writer names its milestone.
    opened: Option<Opened>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Opened {
    fields: Map<String, Value>,
    edge: Option<(String, String)>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct UpdateMilestone {
    uuid: String,
    /// The row version the caller read.
    version: i64,
    changes: Changes,
    at: f64,
    by: String,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Changes {
    title: Option<String>,
    outcome: Option<String>,
    description: Option<String>,
    retro: Option<String>,
    adrs: Option<Vec<String>>,
    archived: Option<bool>,
    /// Why, beside `archived`: a restore keeps none.
    archive_reason: Option<String>,
}

/// The key past every stored milestone's: `m-N`, its number one past the highest, archived ones counted.
///
/// # Errors
/// When the store cannot read them.
pub fn next_key(db: &dyn Store) -> Result<String, Stop> {
    // the counter holds the highest key a prune deleted, so none is issued again
    let keys = db.query_map(
        "SELECT \"key\" FROM milestones \
         UNION ALL SELECT prefix || '-' || last_number FROM task_counters WHERE prefix = 'm'",
        bound![],
        |row| row.get::<String>(0),
    )?;
    let numbers = keys.iter().map(|key| {
        let digits: String = key.chars().filter(char::is_ascii_digit).collect();
        digits.parse::<u64>().map_or(1, |number| number + 1)
    });
    Ok(format!("m-{}", numbers.max().unwrap_or(0)))
}

impl CreateMilestone {
    /// Store the row under the next key, which it answers.
    pub fn apply(&self, transaction: &Transaction, log: &mut dyn EventLog) -> Result<Value, Stop> {
        let key = next_key(transaction)?;
        self.insert(transaction, &key)?;
        if let Some(opened) = &self.opened {
            opened.append(transaction, log, &key)?;
        }
        Ok(json!(key))
    }

    /// Store the row under `key`, which `next_key` drew; its opened event is the caller's to append with it.
    ///
    /// # Errors
    /// When the store refuses the row, one under a key another write took included.
    pub fn insert(&self, db: &dyn Store, key: &str) -> Result<(), Stop> {
        db.execute(
            "INSERT INTO milestones (id, \"key\", title, outcome, description, retro, adrs, archived, at, version, \
             created_by, updated_by, created_on) VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, 0, ?8, 1, ?9, ?9, ?8)",
            bound![
                self.uuid,
                key,
                self.title,
                self.outcome,
                self.description,
                self.retro,
                to_text(&self.adrs),
                stored(db, self.at)?,
                self.by
            ],
        )?;
        if self.adrs.is_empty() {
            return Ok(());
        }
        listed::restate(db, Parent::Milestone(&self.uuid), &self.by)
    }
}

impl Opened {
    fn append(
        &self,
        transaction: &Transaction,
        log: &mut dyn EventLog,
        key: &str,
    ) -> Result<(), Stop> {
        let mut fields = self.fields.clone();
        let named = |name: &str| fields.get(name).and_then(Value::as_str).unwrap_or_default();
        let event_id = format!("{}:{key}:{}", named("machine"), named("event"));
        fields.insert("run".to_owned(), json!(key));
        fields.insert("event_id".to_owned(), json!(event_id));
        if log.append(transaction, &event_id, &fields, self.edge.as_ref())? {
            return Ok(());
        }
        let error = format!("{key} was not stored: its opened event could not be appended");
        Err(Invalid::new("not_stored", error).into())
    }
}

impl UpdateMilestone {
    /// Save the changes over the version read, answering whether they are on the row; an archive is refused while the
    /// milestone holds an open task.
    pub fn apply(&self, db: &dyn Store) -> Result<Value, Stop> {
        if self.changes.archived == Some(true) {
            self.closable(db)?;
        }
        let changes = &self.changes;
        let texts = [
            ("title", &changes.title),
            ("outcome", &changes.outcome),
            ("description", &changes.description),
            ("retro", &changes.retro),
        ];
        let mut columns: Vec<(&str, Sql)> = texts
            .into_iter()
            .filter_map(|(name, value)| Some((name, Sql::Text(value.clone()?))))
            .collect();
        if let Some(adrs) = &changes.adrs {
            columns.push(("adrs", Sql::Text(to_text(adrs))));
        }
        let at = stored(db, self.at)?;
        if let Some(archived) = changes.archived {
            columns.push(("archived", Sql::Integer(archived.into())));
            let since = if archived {
                Sql::Text(at.clone())
            } else {
                Sql::Null
            };
            columns.push(("archived_on", since));
            let reason = changes.archive_reason.clone().filter(|_| archived);
            columns.push(("archive_reason", reason.map_or(Sql::Null, Sql::Text)));
        }
        columns.push(("version", Sql::Integer(self.version + 1)));
        columns.push(("at", Sql::Text(at.clone())));
        columns.push(("updated_by", Sql::Text(self.by.clone())));
        let set: Vec<String> = columns
            .iter()
            .enumerate()
            .map(|(number, (name, _))| format!("{name} = ?{}", number + 3))
            .collect();
        let values: Vec<Sql> = [Sql::Text(self.uuid.clone()), Sql::Integer(self.version)]
            .into_iter()
            .chain(columns.into_iter().map(|(_, value)| value))
            .collect();
        let swapped = db.execute(
            &format!(
                "UPDATE milestones SET {} WHERE id = ?1 AND version = ?2",
                set.join(", ")
            ),
            &values,
        )?;
        if swapped == 1 {
            if changes.adrs.is_some() {
                listed::restate(db, Parent::Milestone(&self.uuid), &self.by)?;
            }
            return Ok(Value::Bool(true));
        }
        // the row already holds this very write when it is one sent again
        let held: Option<i64> = db
            .query_row(
                "SELECT 1 FROM milestones WHERE id = ?1 AND version = ?2 AND at = ?3",
                bound![self.uuid, self.version + 1, at],
                |row| row.get(0),
            )
            .optional()?;
        Ok(Value::Bool(held.is_some()))
    }

    fn closable(&self, db: &dyn Store) -> Result<(), Stop> {
        let open = db.query_map(
            &format!(
                "SELECT t.\"key\" FROM tasks t WHERE t.milestone_id = ?1 AND t.archived_on IS NULL \
                 AND NOT coalesce((SELECT state_id FROM task_lanes WHERE task_id = t.id) IN ({END_STATE_IDS}), 0) ORDER BY length(t.\"key\"), t.\"key\""
            ),
            bound![self.uuid],
            |row| row.get::<String>(0),
        )?;
        if open.is_empty() {
            return Ok(());
        }
        let key: String = db.query_row(
            "SELECT \"key\" FROM milestones WHERE id = ?1",
            bound![self.uuid],
            |row| row.get(0),
        )?;
        let error = format!(
            "{key} holds open tasks {}: a milestone is archived once every task in it is done",
            open.join(", ")
        );
        Err(Invalid::new("milestone_holds_tasks", error).into())
    }
}

/// Close each milestone whose every task has now ended and open each closed one that holds an open task: an activation
/// changes which states end a task and moves no task row, so no trigger on `tasks` follows it.
pub(crate) fn restate_closed(db: &dyn Store) -> Result<(), Stop> {
    let ended = format!(
        "(held.archived_on IS NOT NULL OR coalesce((SELECT state_id FROM task_lanes WHERE task_id = held.id) IN ({END_STATE_IDS}), 0))"
    );
    let open = format!(
        "EXISTS (SELECT 1 FROM tasks held WHERE held.milestone_id = milestones.id AND NOT {ended})"
    );
    let at = stored(db, now())?;
    db.execute(
        &format!(
            "UPDATE milestones SET closed_on = ?1 WHERE closed_on IS NULL AND NOT {open} \
             AND EXISTS (SELECT 1 FROM tasks WHERE milestone_id = milestones.id)"
        ),
        bound![at],
    )?;
    db.execute(
        &format!("UPDATE milestones SET closed_on = NULL WHERE closed_on IS NOT NULL AND {open}"),
        bound![],
    )?;
    Ok(())
}
