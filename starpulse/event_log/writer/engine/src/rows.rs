//! The one-row-per-key writes the writer and the context crates share.

use rusqlite::{ToSql, Transaction, params_from_iter};
use uuid::Uuid;

use crate::{Store, bound};

/// Give the machine of id `machine` a row for state `key`: one it is drawn with may have none yet.
///
/// # Errors
/// What the store answers when the statement fails.
pub fn declare_state(db: &dyn Store, machine: &str, key: &str) -> rusqlite::Result<()> {
    db.execute(
        "INSERT INTO machine_states (id, machine_id, key, label) VALUES (?1, ?2, ?3, ?3) \
         ON CONFLICT DO NOTHING",
        bound![Uuid::now_v7().to_string(), machine, key],
    )?;
    Ok(())
}

/// The id of the machine `name`, a row made for a machine no version has been activated for yet.
///
/// # Errors
/// What the store answers when a statement fails.
pub fn machine_id(db: &dyn Store, name: &str) -> rusqlite::Result<String> {
    db.execute(
        "INSERT INTO machines (id, name) VALUES (?1, ?2) ON CONFLICT DO NOTHING",
        bound![Uuid::now_v7().to_string(), name],
    )?;
    db.query_row(
        "SELECT id FROM machines WHERE name = ?1",
        bound![name],
        |row| row.get(0),
    )
}

/// Insert the row `key` names with `columns` under a new id, or set only those columns of the row already there.
///
/// # Errors
/// What the store answers when the statement fails.
pub fn upsert(
    transaction: &Transaction,
    table: &str,
    key: &str,
    value: &dyn ToSql,
    columns: &[(&str, &dyn ToSql)],
) -> rusqlite::Result<()> {
    let names: String = columns.iter().flat_map(|&(name, _)| [", ", name]).collect();
    let places = ", ?".repeat(columns.len());
    let set: Vec<String> = columns
        .iter()
        .map(|(name, _)| format!("{name} = excluded.{name}"))
        .collect();
    let then = if set.is_empty() {
        "NOTHING".to_owned()
    } else {
        format!("UPDATE SET {}", set.join(", "))
    };
    let statement = format!(
        "INSERT INTO {table} (id, {key}{names}) VALUES (?, ?{places}) ON CONFLICT ({key}) DO {then}"
    );
    let id = Uuid::now_v7().to_string();
    let values = [&id as &dyn ToSql, value]
        .into_iter()
        .chain(columns.iter().map(|(_, value)| *value));
    transaction.execute(&statement, params_from_iter(values))?;
    Ok(())
}
