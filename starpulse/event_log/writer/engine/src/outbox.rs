//! The queue of events a committed write owes the other processes.

use serde::Serialize;
use uuid::Uuid;

use crate::json::to_text;
use crate::{Store, bound};

/// Queue the event for the drain; false when `event_id` was queued before.
///
/// # Errors
///
/// Fails when the store refuses the row.
pub fn queue<T: Serialize>(
    db: &dyn Store,
    stream: &str,
    event_id: &str,
    fields: &T,
) -> rusqlite::Result<bool> {
    let queued = db.execute(
        "INSERT INTO event_outbox (id, seq, stream, event_id, fields, at) \
         VALUES (?1, (SELECT coalesce(max(seq), 0) + 1 FROM event_outbox), ?2, ?3, ?4, \
         strftime('%Y-%m-%d %H:%M:%f', 'now') || '000') ON CONFLICT DO NOTHING",
        bound![
            Uuid::now_v7().to_string(),
            stream,
            event_id,
            to_text(fields)
        ],
    )?;
    Ok(queued == 1)
}
