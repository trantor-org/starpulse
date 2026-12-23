//! The text a JSON column keeps, and the value it reads back.

use rusqlite::types::Type;
use serde::Serialize;
use serde::de::DeserializeOwned;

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
