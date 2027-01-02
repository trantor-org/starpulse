//! The doc index's rows; the doc files stay with the caller, written and undone around the row.

use std::collections::{HashMap, HashSet};

use rusqlite::OptionalExtension;
use serde::Deserialize;
use serde_json::{Map, Value, json};
use starpulse_engine::time::stored;
use starpulse_engine::{Stop, Store, bound, outbox, to_text};
use uuid::Uuid;

use crate::refusal::Invalid;
use crate::task_write::now;

const ARCHIVE: &str = "archive/docs/";

/// What a replaced row hands on.
struct Replaced {
    id: String,
    creator: String,
    /// Its `archived_on` with `archive_reason`.
    archived: (Option<String>, Option<String>),
    /// Its `task_id` with `milestone_id`, which the row replacing it keeps.
    owner: (Option<String>, Option<String>),
    /// The retry key its create was sent under.
    request_key: Option<String>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct PutDocs {
    rows: Vec<Doc>,
    /// A path whose row goes with these, so a doc that moved has one row at every moment.
    replacing: Option<String>,
    by: String,
    /// Set for the one new doc of a create.
    filed: Option<Filed>,
    /// The `machine:events` entry of a doc these rows archive.
    archived: Option<Map<String, Value>>,
    /// Why they archive it.
    reason: Option<String>,
    /// Whether a milestone keeps one open specification, which a second one is answered for rather than written.
    #[serde(default)]
    single_spec: bool,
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
    target_path: Option<String>,
    target_url: Option<String>,
    target_document_id: Option<String>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Filed {
    /// The least id of a doc to answer instead when its title and owner are this one's, none to answer no other.
    since: Option<String>,
    besides: Vec<String>,
    /// The create's retry key, kept on the doc. With one, the doc to answer is the one filed under it, never one
    /// that only shares the title.
    #[serde(default)]
    request_key: Option<String>,
}

impl PutDocs {
    /// Write the rows, each replacing the row of its path. A create answers `{held}` for the doc its owner already filed
    /// under its retry key, or under the title where it has none, and `{taken}` when another doc holds its number. With `single_spec`, a second open
    /// specification of a milestone answers `{spec}`.
    ///
    /// # Errors
    /// When the store refuses a statement.
    pub fn apply(&self, db: &dyn Store) -> Result<Value, Stop> {
        if let (Some(filed), Some(doc)) = (&self.filed, self.rows.first()) {
            if let Some(held) = filed.held(db, doc)? {
                return Ok(json!({ "held": held }));
            }
            let taken: bool = db.query_row(
                "SELECT EXISTS (SELECT 1 FROM documents WHERE \"key\" = ?1 AND path != ?2)",
                bound![doc.key, doc.path],
                |row| row.get(0),
            )?;
            if taken {
                return Ok(json!({ "taken": true }));
            }
        }
        if self.single_spec && self.second_spec(db)? {
            return Ok(json!({ "spec": true }));
        }
        // only the send that removes the doc's open row archives it: a repeated one queues nothing
        if self.put(db)?
            && let Some(fields) = &self.archived
        {
            let id = format!("machine:events:{}", Uuid::now_v7().simple());
            outbox::queue(db, "machine:events", &id, fields)?;
        }
        Ok(Value::Bool(true))
    }

    /// Whether a row is an open specification of a milestone that has another, the rows these replace aside.
    fn second_spec(&self, db: &dyn Store) -> Result<bool, Stop> {
        for doc in &self.rows {
            if doc.r#type != "specification" || doc.path.starts_with(ARCHIVE) {
                continue;
            }
            let held: bool = db.query_row(
                "SELECT EXISTS (SELECT 1 FROM documents WHERE milestone_id = ?1 AND type = 'specification' \
                 AND path LIKE 'docs/%' AND path != ?2 AND path IS NOT ?3)",
                bound![doc.milestone_id, doc.path, self.replacing],
                |row| row.get(0),
            )?;
            if held {
                return Ok(true);
            }
        }
        Ok(false)
    }

    /// Replace the rows of these paths, answering whether `replacing` had one. A row keeps the `created_by` and the UUID
    /// of the one it replaces, and an archived one its `archived_on` and `archive_reason`; a move into the archive takes
    /// the time and the reason given. The task or milestone of the doc it is stays as created: another is refused.
    fn put(&self, db: &dyn Store) -> Result<bool, Stop> {
        let gone = self
            .rows
            .iter()
            .map(|doc| doc.path.as_str())
            .chain(self.replacing.as_deref());
        let mut replaced: HashMap<&str, Replaced> = HashMap::new();
        for path in gone {
            let found = db
                .query_row(
                    "DELETE FROM documents WHERE path = ?1 \
                     RETURNING id, created_by, archived_on, archive_reason, task_id, milestone_id, request_key",
                    bound![path],
                    |row| {
                        Ok(Replaced {
                            id: row.get(0)?,
                            creator: row.get(1)?,
                            archived: (row.get(2)?, row.get(3)?),
                            owner: (row.get(4)?, row.get(5)?),
                            request_key: row.get(6)?,
                        })
                    },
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
                let held: bool = db.query_row(
                    "SELECT EXISTS (SELECT 1 FROM documents WHERE id = ?1)",
                    bound![named],
                    |row| row.get(0),
                )?;
                if held {
                    taken.insert(named.to_owned());
                }
            }
        }
        for doc in &self.rows {
            let before = replaced.get(doc.path.as_str());
            // a moved doc is the row it left, whatever stale row its new path held
            if let Some(was) = former.or(before)
                && (&was.owner.0, &was.owner.1) != (&doc.task_id, &doc.milestone_id)
            {
                let error = format!("{} keeps the task or milestone it was created on", doc.key);
                return Err(Invalid::new("parent_changed", error).into());
            }
            let chosen = [
                doc.named(),
                before.map(|row| row.id.as_str()),
                former.map(|row| row.id.as_str()),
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
            let creator = before.or(former).map_or(&self.by, |row| &row.creator);
            let (archived_on, archive_reason) = match (before, former) {
                _ if !doc.path.starts_with(ARCHIVE) => (None, None),
                (_, Some(_)) if self.archived.is_some() => {
                    (Some(stored(db, now())?), self.reason.clone())
                }
                _ => before
                    .or(former)
                    .map_or((None, None), |row| row.archived.clone()),
            };
            let request_key = before.or(former).map_or_else(
                || {
                    self.filed
                        .as_ref()
                        .and_then(|filed| filed.request_key.clone())
                },
                |row| row.request_key.clone(),
            );
            db.execute(
                "INSERT INTO documents (id, \"key\", path, title, type, names, task_id, milestone_id, created_by, \
                 updated_by, archived_on, archive_reason, target_path, target_url, target_document_id, request_key) \
                 VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?11, ?12, ?13, ?14, ?15, ?16)",
                bound![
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
                    archived_on,
                    archive_reason,
                    doc.target_path,
                    doc.target_url,
                    doc.target_document_id,
                    request_key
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
    /// The first doc its owner filed since `since` under the retry key, open or archived; with no key, the first open
    /// one under `doc`'s title, its own row and `besides` left out.
    fn held(&self, db: &dyn Store, doc: &Doc) -> rusqlite::Result<Option<String>> {
        let Some(since) = &self.since else {
            return Ok(None);
        };
        if let Some(key) = &self.request_key {
            return db
                .query_row(
                    "SELECT \"key\" FROM documents WHERE id >= ?1 AND substr(id, 15, 1) = '7' AND request_key = ?2 \
                     AND task_id IS ?3 AND milestone_id IS ?4 ORDER BY id LIMIT 1",
                    bound![since, key, doc.task_id, doc.milestone_id],
                    |row| row.get(0),
                )
                .optional();
        }
        db.query_row(
                "SELECT \"key\" FROM documents WHERE id >= ?1 AND substr(id, 15, 1) = '7' AND title = ?2 \
                 AND task_id IS ?3 AND milestone_id IS ?4 AND path LIKE 'docs/%' AND path != ?5 \
                 AND path NOT LIKE 'docs/listed/%' AND \"key\" NOT IN (SELECT value FROM json_each(?6)) ORDER BY id LIMIT 1",
                bound![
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
