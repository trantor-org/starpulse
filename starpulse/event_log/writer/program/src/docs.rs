//! The doc index's rows; the doc files stay with the caller, written and undone around the row.

use std::collections::{HashMap, HashSet};

use rusqlite::{OptionalExtension, Transaction, params};
use serde::Deserialize;
use serde_json::{Map, Value, json};
use starpulse_engine::time::stored;
use uuid::Uuid;

use crate::events;
use crate::task_write::now;
use crate::writes::{Stop, to_text};

const ARCHIVE: &str = "archive/docs/";

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct PutDocs {
    rows: Vec<Doc>,
    /// A path whose row goes with these, so a doc that moved has one row at every moment.
    replacing: Option<String>,
    by: String,
    /// Set for the one new doc of a create.
    filed: Option<Filed>,
    /// The `machine:events` entry of a doc these rows archive.
    archived: Option<Map<String, Value>>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Doc {
    path: String,
    key: String,
    title: String,
    r#type: String,
    names: Option<String>,
    task_id: Option<String>,
    milestone_id: Option<String>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Filed {
    /// The least id of a doc to answer instead when its title and owner are this one's, none to answer no other.
    since: Option<String>,
    besides: Vec<String>,
}

impl PutDocs {
    /// Write the rows, each replacing the row of its path. A create answers `{held}` for the doc its owner already filed
    /// under the title, and `{taken}` when another doc holds its number.
    pub(crate) fn apply(&self, transaction: &Transaction) -> Result<Value, Stop> {
        if let (Some(filed), Some(doc)) = (&self.filed, self.rows.first()) {
            if let Some(held) = filed.held(transaction, doc)? {
                return Ok(json!({ "held": held }));
            }
            let taken: bool = transaction.query_row(
                "SELECT EXISTS (SELECT 1 FROM documents WHERE \"key\" = ?1 AND path != ?2)",
                [&doc.key, &doc.path],
                |row| row.get(0),
            )?;
            if taken {
                return Ok(json!({ "taken": true }));
            }
        }
        // only the send that removes the doc's open row archives it: a repeated one queues nothing
        if self.put(transaction)?
            && let Some(fields) = &self.archived
        {
            let id = format!("machine:events:{}", Uuid::now_v7().simple());
            events::queue(transaction, "machine:events", &id, fields)?;
        }
        Ok(Value::Bool(true))
    }

    /// Replace the rows of these paths, answering whether `replacing` had one. A row keeps the `created_by` and the UUID
    /// of the one it replaces, and an archived one its `archived_on`; a move into the archive takes the time.
    fn put(&self, transaction: &Transaction) -> Result<bool, Stop> {
        let gone = self
            .rows
            .iter()
            .map(|doc| doc.path.as_str())
            .chain(self.replacing.as_deref());
        let mut replaced: HashMap<&str, (String, String, Option<String>)> = HashMap::new();
        for path in gone {
            let found = transaction
                .query_row(
                    "DELETE FROM documents WHERE path = ?1 RETURNING id, created_by, archived_on",
                    [path],
                    |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?)),
                )
                .optional()?;
            if let Some(found) = found {
                replaced.insert(path, found);
            }
        }
        let former = self
            .replacing
            .as_deref()
            .and_then(|path| replaced.get(path));
        let mut taken = HashSet::new();
        for doc in &self.rows {
            if let Some(named) = doc.named() {
                let held: bool = transaction.query_row(
                    "SELECT EXISTS (SELECT 1 FROM documents WHERE id = ?1)",
                    [named],
                    |row| row.get(0),
                )?;
                if held {
                    taken.insert(named.to_owned());
                }
            }
        }
        for doc in &self.rows {
            let before = replaced.get(doc.path.as_str());
            let chosen = [
                doc.named(),
                before.map(|(id, ..)| id.as_str()),
                former.map(|(id, ..)| id.as_str()),
            ]
            .into_iter()
            .flatten()
            .find(|id| !taken.contains(*id))
            .map_or_else(|| Uuid::now_v7().to_string(), str::to_owned);
            taken.insert(chosen.clone());
            // when another row holds the UUID its names hold, this row names its own id instead
            let names = match doc.named() {
                Some(lost) if lost != chosen => {
                    let kept = doc.names.as_deref().unwrap_or_default().split_whitespace();
                    let kept: Vec<&str> = kept
                        .map(|name| if name == lost { &chosen } else { name })
                        .collect();
                    Some(kept.join(" "))
                }
                _ => doc.names.clone(),
            };
            let creator = before
                .or(former)
                .map_or(&self.by, |(_, creator, _)| creator);
            let archived_on = match (before, former) {
                _ if !doc.path.starts_with(ARCHIVE) => None,
                (_, Some(_)) if self.archived.is_some() => Some(stored(transaction, now())?),
                _ => before.or(former).and_then(|(.., since)| since.clone()),
            };
            transaction.execute(
                "INSERT INTO documents (id, \"key\", path, title, type, names, task_id, milestone_id, created_by, \
                 updated_by, archived_on) VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?11)",
                params![
                    chosen,
                    doc.key,
                    doc.path,
                    doc.title,
                    doc.r#type,
                    names,
                    doc.task_id,
                    doc.milestone_id,
                    creator,
                    self.by,
                    archived_on
                ],
            )?;
        }
        Ok(former.is_some())
    }
}

impl Doc {
    /// The first UUID its `names` hold.
    fn named(&self) -> Option<&str> {
        let names = self.names.as_deref().unwrap_or_default();
        names
            .split_whitespace()
            .find(|name| name.len() == 36 && Uuid::try_parse(name).is_ok())
    }
}

impl Filed {
    /// The first open doc filed since `since` under `doc`'s title by its owner, its own row and `besides` left out.
    fn held(&self, transaction: &Transaction, doc: &Doc) -> rusqlite::Result<Option<String>> {
        let Some(since) = &self.since else {
            return Ok(None);
        };
        transaction
            .query_row(
                "SELECT \"key\" FROM documents WHERE id >= ?1 AND substr(id, 15, 1) = '7' AND title = ?2 \
                 AND task_id IS ?3 AND milestone_id IS ?4 AND path LIKE 'docs/%' AND path != ?5 \
                 AND \"key\" NOT IN (SELECT value FROM json_each(?6)) ORDER BY id LIMIT 1",
                params![
                    since,
                    doc.title,
                    doc.task_id,
                    doc.milestone_id,
                    doc.path,
                    to_text(&self.besides)
                ],
                |row| row.get(0),
            )
            .optional()
    }
}
