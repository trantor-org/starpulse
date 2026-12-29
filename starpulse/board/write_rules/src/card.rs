//! A task's card and etag as its write finds or leaves them, read in that write's transaction by the read model's own
//! queries, so the caller that asked for them reads nothing back.

use std::fmt::Write as _;

use rusqlite::{Connection, OptionalExtension, named_params};
use serde::Deserialize;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};

/// The read model's queries of one task, which the caller sends with its write so no copy of them is kept here. A
/// reload runs the old API beside the new writer, so a write may name none: its card is null and its etag stale.
#[derive(Clone, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Queries {
    /// The card of the task keyed `:task` as a `/api/v1` read answers it, and the row parts the caller draws the rest
    /// of its fields from.
    card: String,
    /// The editable values of the task keyed `?1` as one JSON array, which the etag hashes.
    editable: String,
}

impl Queries {
    /// The card of the task keyed `key` as `{card, row, etag}`, null for a task no row holds: the card's JSON text, the
    /// row parts and the etag. `attention` is the key of the lane whose card draws the ask it holds, empty on a board
    /// with none.
    pub(crate) fn drawn(
        &self,
        db: &Connection,
        key: &str,
        attention: &str,
    ) -> rusqlite::Result<Value> {
        let named = named_params! { ":task": key, ":machine": "board", ":attention": attention };
        let mut query = db.prepare_cached(&self.card)?;
        let read = |row: &rusqlite::Row| Ok((row.get::<_, String>(0)?, row.get::<_, String>(1)?));
        let Some((card, row)) = query.query_row(named, read).optional()? else {
            return Ok(Value::Null);
        };
        let row: Value = serde_json::from_str(&row).map_err(|error| {
            rusqlite::Error::FromSqlConversionFailure(
                1,
                rusqlite::types::Type::Text,
                Box::new(error),
            )
        })?;
        Ok(json!({ "card": card, "row": row, "etag": self.etag(db, key)? }))
    }

    /// The etag of the task keyed `key`, none for a task no row holds. It hashes the values written compactly, as the
    /// read model's `etag_of` does.
    pub(crate) fn etag(&self, db: &Connection, key: &str) -> rusqlite::Result<Option<String>> {
        let editable: Option<Vec<u8>> = db
            .prepare_cached(&self.editable)?
            .query_row([key], |row| row.get(0))
            .optional()?;
        Ok(editable.map(|editable| {
            let values: Value = serde_json::from_slice(&editable).unwrap_or_default();
            let digest = Sha256::digest(values.to_string().as_bytes());
            digest.iter().take(8).fold(String::new(), |mut hex, byte| {
                let _ = write!(hex, "{byte:02x}");
                hex
            })
        }))
    }
}
