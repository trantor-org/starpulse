//! The one-row-per-key writes the writer and the context crates share.

use rusqlite::{ToSql, Transaction, params_from_iter};
use uuid::Uuid;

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
