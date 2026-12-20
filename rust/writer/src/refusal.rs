//! What the writer says of a write its rules do not allow, and Python's spelling of a value in those words.

use std::fmt::Write as _;

use serde::Serialize;
use serde_json::Value;

/// A write judged and refused: nothing of it was kept. `code` is the API's code for the refusal.
#[derive(Debug, Serialize)]
pub struct Invalid {
    pub code: &'static str,
    pub error: String,
    /// The harness that cannot start sessions.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub chosen: Option<String>,
    /// The faults of a body, as Pydantic reports them.
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub faults: Vec<Value>,
    /// The skill a broken board rule names.
    #[serde(skip_serializing_if = "String::is_empty")]
    pub skill: String,
}

impl Invalid {
    pub(crate) fn new(code: &'static str, error: impl Into<String>) -> Self {
        Self {
            code,
            error: error.into(),
            chosen: None,
            faults: Vec::new(),
            skill: String::new(),
        }
    }

    pub(crate) fn setting(error: impl Into<String>) -> Self {
        Self::new("invalid_setting", error)
    }

    pub(crate) fn adapter(error: impl Into<String>) -> Self {
        Self::new("invalid_adapter_settings", error)
    }
}

/// What Python takes `value` for in a condition.
pub(crate) fn truthy(value: &Value) -> bool {
    match value {
        Value::Null => false,
        Value::Bool(flag) => *flag,
        Value::Number(number) => number.as_f64() != Some(0.0),
        Value::String(text) => !text.is_empty(),
        Value::Array(items) => !items.is_empty(),
        Value::Object(entries) => !entries.is_empty(),
    }
}

/// `value` as Python's `repr` writes what JSON reads it into.
pub(crate) fn repr(value: &Value) -> String {
    match value {
        Value::Null => "None".to_owned(),
        Value::Bool(true) => "True".to_owned(),
        Value::Bool(false) => "False".to_owned(),
        Value::Number(number) => match number.as_f64() {
            Some(float) if number.is_f64() => format!("{float:?}"),
            _ => number.to_string(),
        },
        Value::String(text) => quoted(text),
        Value::Array(items) => {
            let items: Vec<String> = items.iter().map(repr).collect();
            format!("[{}]", items.join(", "))
        }
        Value::Object(entries) => {
            let entries: Vec<String> = entries
                .iter()
                .map(|(key, value)| format!("{}: {}", quoted(key), repr(value)))
                .collect();
            format!("{{{}}}", entries.join(", "))
        }
    }
}

pub(crate) fn quoted(text: &str) -> String {
    let quote = if text.contains('\'') && !text.contains('"') {
        '"'
    } else {
        '\''
    };
    let mut written = String::from(quote);
    for letter in text.chars() {
        match letter {
            '\\' => written.push_str("\\\\"),
            '\n' => written.push_str("\\n"),
            '\r' => written.push_str("\\r"),
            '\t' => written.push_str("\\t"),
            _ if letter == quote => {
                written.push('\\');
                written.push(letter);
            }
            _ if letter.is_control() => {
                write!(written, "\\x{:02x}", u32::from(letter)).expect("a String takes any text");
            }
            _ => written.push(letter),
        }
    }
    written.push(quote);
    written
}
