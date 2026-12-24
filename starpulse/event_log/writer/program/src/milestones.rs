//! The milestone rows: a create draws the next key and appends its opened event with the row, and a change swaps the
//! row by the version it was read at.

use rusqlite::types::Value as Sql;
use rusqlite::{OptionalExtension, Transaction, params, params_from_iter};
use serde::Deserialize;
use serde_json::{Map, Value, json};
use starpulse_engine::time::stored;

use crate::events;
use crate::machines::Machines;
use crate::refusal::Invalid;
use crate::writes::{Stop, to_text};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct CreateMilestone {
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
pub(crate) struct UpdateMilestone {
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
}

impl CreateMilestone {
    /// Store the row under the next key, which it answers.
    pub(crate) fn apply(
        &self,
        transaction: &Transaction,
        machines: &mut Machines,
    ) -> Result<Value, Stop> {
        let mut keys = transaction.prepare_cached("SELECT \"key\" FROM milestones")?;
        let mut next = 0;
        for key in keys.query_map([], |row| row.get::<_, String>(0))? {
            let digits: String = key?.chars().filter(char::is_ascii_digit).collect();
            next = next.max(digits.parse::<u64>().map_or(1, |number| number + 1));
        }
        let key = format!("m-{next}");
        transaction.execute(
            "INSERT INTO milestones (id, \"key\", title, outcome, description, retro, adrs, archived, at, version, \
             created_by, updated_by) VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, 0, ?8, 1, ?9, ?9)",
            params![
                self.uuid,
                key,
                self.title,
                self.outcome,
                self.description,
                self.retro,
                to_text(&self.adrs),
                stored(transaction, self.at)?,
                self.by
            ],
        )?;
        if let Some(opened) = &self.opened {
            opened.append(transaction, machines, &key)?;
        }
        Ok(json!(key))
    }
}

impl Opened {
    fn append(
        &self,
        transaction: &Transaction,
        machines: &mut Machines,
        key: &str,
    ) -> Result<(), Stop> {
        let mut fields = self.fields.clone();
        let named = |name: &str| fields.get(name).and_then(Value::as_str).unwrap_or_default();
        let event_id = format!("{}:{key}:{}", named("machine"), named("event"));
        fields.insert("run".to_owned(), json!(key));
        fields.insert("event_id".to_owned(), json!(event_id));
        let appended = events::append(
            transaction,
            machines,
            "machine:events",
            &event_id,
            &fields,
            None,
            self.edge.as_ref(),
        )?;
        if appended[1] == json!(true) {
            return Ok(());
        }
        let error = format!("{key} was not stored: its opened event could not be appended");
        Err(Invalid::new("not_stored", error).into())
    }
}

impl UpdateMilestone {
    /// Save the changes over the version read, answering whether they are on the row; an archive is refused while the
    /// milestone holds an open task.
    pub(crate) fn apply(&self, transaction: &Transaction) -> Result<Value, Stop> {
        if self.changes.archived == Some(true) {
            self.closable(transaction)?;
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
        if let Some(archived) = changes.archived {
            columns.push(("archived", Sql::Integer(archived.into())));
        }
        let at = stored(transaction, self.at)?;
        columns.push(("version", Sql::Integer(self.version + 1)));
        columns.push(("at", Sql::Text(at.clone())));
        columns.push(("updated_by", Sql::Text(self.by.clone())));
        let set: Vec<String> = columns
            .iter()
            .enumerate()
            .map(|(number, (name, _))| format!("{name} = ?{}", number + 3))
            .collect();
        let values = [Sql::Text(self.uuid.clone()), Sql::Integer(self.version)]
            .into_iter()
            .chain(columns.into_iter().map(|(_, value)| value));
        let swapped = transaction.execute(
            &format!(
                "UPDATE milestones SET {} WHERE id = ?1 AND version = ?2",
                set.join(", ")
            ),
            params_from_iter(values),
        )?;
        if swapped == 1 {
            return Ok(Value::Bool(true));
        }
        // the row already holds this very write when it is one sent again
        let held: Option<i64> = transaction
            .query_row(
                "SELECT 1 FROM milestones WHERE id = ?1 AND version = ?2 AND at = ?3",
                params![self.uuid, self.version + 1, at],
                |row| row.get(0),
            )
            .optional()?;
        Ok(Value::Bool(held.is_some()))
    }

    fn closable(&self, transaction: &Transaction) -> Result<(), Stop> {
        let mut open = transaction.prepare_cached(
            "SELECT t.\"key\" FROM tasks t LEFT JOIN machine_states s ON s.id = t.state_id \
             WHERE t.milestone_id = ?1 AND t.archived_on IS NULL AND s.role IS NOT 'done' \
             ORDER BY length(t.\"key\"), t.\"key\"",
        )?;
        let open = open
            .query_map([&self.uuid], |row| row.get::<_, String>(0))?
            .collect::<rusqlite::Result<Vec<_>>>()?;
        if open.is_empty() {
            return Ok(());
        }
        let key: String = transaction.query_row(
            "SELECT \"key\" FROM milestones WHERE id = ?1",
            [&self.uuid],
            |row| row.get(0),
        )?;
        let error = format!(
            "{key} holds open tasks {}: a milestone is archived once every task in it is done",
            open.join(", ")
        );
        Err(Invalid::new("milestone_holds_tasks", error).into())
    }
}
