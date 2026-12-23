//! The text a JSON column keeps and the value it reads back, and a JSON value as any other column binds it.

use rusqlite::types::{Type, Value as Sql};
use serde::Serialize;
use serde::de::DeserializeOwned;
use serde_json::Value;

/// The value the JSON column `column` keeps; one that does not read fails the write, so nothing is written over it.
pub fn from_text<T: DeserializeOwned>(column: usize, text: &str) -> rusqlite::Result<T> {
    serde_json::from_str(text).map_err(|error| {
        rusqlite::Error::FromSqlConversionFailure(column, Type::Text, Box::new(error))
    })
}

/// The text a JSON column keeps; serializing a parsed value cannot fail.
///
/// # Panics
///
/// Only for a value that is not JSON, which no caller holds.
pub fn to_text<T: Serialize>(value: &T) -> String {
    serde_json::to_string(value).expect("a parsed value serializes")
}

/// `value` as a column that is not JSON binds it: an array or object binds as NULL.
#[must_use]
pub fn cell(value: &Value) -> Sql {
    match value {
        Value::Bool(flag) => Sql::Integer(i64::from(*flag)),
        Value::Number(number) => number
            .as_i64()
            .map(Sql::Integer)
            .or_else(|| number.as_f64().map(Sql::Real))
            .unwrap_or(Sql::Null),
        Value::String(text) => Sql::Text(text.clone()),
        _ => Sql::Null,
    }
}
