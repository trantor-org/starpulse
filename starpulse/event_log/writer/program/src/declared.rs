//! The rows of what settings and the program declare, which give each its `id`.

use rusqlite::{Transaction, params};
use uuid::Uuid;

use starpulse_engine::Stop;

/// Give each account, as `(harness, name)`, harness and adapter named a row if it has none, leaving a stored one as it
/// is. An adapter's new row is off with no settings.
pub(crate) fn keep(
    transaction: &Transaction,
    accounts: &[(String, String)],
    harnesses: &[String],
    adapters: &[String],
    updated_on: &str,
) -> Result<(), Stop> {
    for (harness, name) in accounts {
        transaction.execute(
            "INSERT INTO accounts (id, harness, name) VALUES (?, ?, ?) ON CONFLICT DO NOTHING",
            params![Uuid::now_v7().to_string(), harness, name],
        )?;
    }
    for harness in harnesses {
        transaction.execute(
            "INSERT INTO harnesses (id, name) VALUES (?, ?) ON CONFLICT DO NOTHING",
            params![Uuid::now_v7().to_string(), harness],
        )?;
    }
    for adapter in adapters {
        transaction.execute(
            "INSERT INTO adapter_config (id, name, enabled, settings, updated_on) VALUES (?, ?, 0, '{}', ?) \
             ON CONFLICT DO NOTHING",
            params![Uuid::now_v7().to_string(), adapter, updated_on],
        )?;
    }
    Ok(())
}
