//! What the engine makes of a machine's text, as the JSON its Python callers read: the answer asked for, or the
//! `error` and `line` of a refusal.

use serde_json::{Value, json};

use crate::machine::{Machine, Refused, document, document_json, refused};

/// The `document` the machine `text` holds, checked against the schema.
#[must_use]
pub fn read(text: &str) -> String {
    match document(text) {
        Ok(node) => json!({ "document": node.to_json() }),
        Err(refused) => json!(refused),
    }
    .to_string()
}

fn parsed(json_text: &str) -> Result<Value, Refused> {
    serde_json::from_str(json_text).map_err(|error| refused(error.to_string()))
}

/// Nothing when the schema takes the document `json_text` holds.
#[must_use]
pub fn checked(json_text: &str) -> String {
    match parsed(json_text).and_then(|value| document_json(&value)) {
        Ok(_) => json!({}),
        Err(refused) => json!(refused),
    }
    .to_string()
}

/// The `tables` a machine document the schema has accepted, as `json_text`, compiles to.
#[must_use]
pub fn compiled(json_text: &str) -> String {
    match parsed(json_text).and_then(|value| Machine::accepted(&value)) {
        Ok(machine) => json!({ "tables": machine }),
        Err(refused) => json!(refused),
    }
    .to_string()
}
