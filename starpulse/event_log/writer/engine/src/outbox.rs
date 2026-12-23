//! The queue of events a committed write owes the other processes.

use rusqlite::{Transaction, params};
use serde::Serialize;
use uuid::Uuid;

use crate::json::to_text;

/// Queue the event for the drain; false when `event_id` was queued before.
///
/// # Errors
///
/// Fails when the store refuses the row.
pub fn queue<T: Serialize>(
    transaction: &Transaction,
    stream: &str,
    event_id: &str,
    fields: &T,
) -> rusqlite::Result<bool> {
    let queued = transaction
        .prepare_cached(
            "INSERT INTO event_outbox (id, seq, stream, event_id, fields, at) \
             VALUES (?1, (SELECT coalesce(max(seq), 0) + 1 FROM event_outbox), ?2, ?3, ?4, \
             strftime('%Y-%m-%d %H:%M:%f', 'now') || '000') ON CONFLICT DO NOTHING",
        )?
        .execute(params![
            Uuid::now_v7().to_string(),
            stream,
            event_id,
            to_text(fields)
        ])?;
    Ok(queued == 1)
}
