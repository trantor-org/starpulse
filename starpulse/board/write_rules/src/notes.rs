//! A task's comment and the task actor's memory of a task: each adds to the row as it stands, so its caller reads
//! nothing of the task first. The answer is false for a row that takes no such write.

use rusqlite::{OptionalExtension, Transaction, params};
use serde::Deserialize;
use serde_json::{Map, Value, json};

use crate::board;
use crate::card::Queries;
use crate::create::{add_comment, raise, touched};
use crate::task_write::now;
use starpulse_engine::time::stored;
use starpulse_engine::{Stop, to_text};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct CommentTask {
    /// The task's key or UUID.
    task: String,
    texts: Vec<String>,
    actor: String,
    /// Who the row names as writer.
    by: String,
    /// The policy actions that led to the write, "" for a person's.
    depth: String,
    /// The key of the lane whose card draws its ask, of a comment that answers the task's card as it leaves it.
    #[serde(default)]
    card: Option<String>,
    /// The queries that draw it.
    #[serde(default)]
    queries: Option<Queries>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct RememberTask {
    task: String,
    /// The task's whole memory.
    memory: Map<String, Value>,
    actor: String,
    by: String,
    depth: String,
}

/// The key, UUID and archived flag of the row `task` names by its key or UUID.
fn standing(db: &Transaction, task: &str) -> rusqlite::Result<Option<(String, String, bool)>> {
    let query = format!(
        "SELECT t.\"key\", t.id, {} FROM tasks t WHERE t.\"key\" = ?1 OR t.id = ?1",
        board::ARCHIVED
    );
    db.query_row(&query, [task], |row| {
        Ok((row.get(0)?, row.get(1)?, row.get(2)?))
    })
    .optional()
}

impl CommentTask {
    /// Add the comments to a task that is not archived, answering true, or `{card}` when it is asked for.
    pub fn apply(&self, db: &Transaction) -> Result<Value, Stop> {
        let Some((key, uuid, false)) = standing(db, &self.task)? else {
            return Ok(Value::Bool(false));
        };
        let at = stored(db, now())?;
        for text in &self.texts {
            add_comment(db, &uuid, (&at, &self.actor, &self.by, text), false)?;
        }
        let count = i64::try_from(self.texts.len()).unwrap_or(0);
        let version = touched(db, &uuid, count, &at, &self.by)?;
        let events = (version - count + 1..).zip(&self.texts);
        let events = events.map(|(at, text)| (at, "CommentAdded", json!({ "text": text })));
        raise(
            db,
            (&self.depth, &self.actor),
            (&key, &uuid),
            &["CommentAdded".to_owned()],
            events.collect(),
        )?;
        match &self.card {
            Some(attention) => {
                let queries = self.queries.as_ref();
                let card = queries.map(|queries| queries.drawn(db, &key, attention));
                Ok(json!({ "card": card.transpose()? }))
            }
            None => Ok(Value::Bool(true)),
        }
    }
}

impl RememberTask {
    /// Keep the memory in place of the one the row holds.
    pub fn apply(&self, db: &Transaction) -> Result<Value, Stop> {
        let Some((key, uuid, _)) = standing(db, &self.task)? else {
            return Ok(Value::Bool(false));
        };
        let at = stored(db, now())?;
        db.execute(
            "UPDATE tasks SET actor_memory = ?2 WHERE id = ?1",
            params![uuid, to_text(&self.memory)],
        )?;
        let version = touched(db, &uuid, 1, &at, &self.by)?;
        let changed = json!({ "changes": { "actor_memory": self.memory } });
        raise(
            db,
            (&self.depth, &self.actor),
            (&key, &uuid),
            &["actor_memory".to_owned()],
            vec![(version, "FieldsEdited", changed)],
        )?;
        Ok(Value::Bool(true))
    }
}
