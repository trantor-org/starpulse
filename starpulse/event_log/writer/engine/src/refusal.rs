//! What the writer says of a write its rules do not allow, and Python's spelling of a value in those words.

use serde::Serialize;
use serde_json::Value;

pub use starpulse_contracts::{quoted, repr};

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
    /// The skill a broken board rule names, boxed with `rule` so a refusal stays a small `Err`.
    #[serde(skip_serializing_if = "str::is_empty")]
    pub skill: Box<str>,
    /// The key of the broken board rule.
    #[serde(skip_serializing_if = "str::is_empty")]
    pub rule: Box<str>,
}

impl Invalid {
    pub fn new(code: &'static str, error: impl Into<String>) -> Self {
        Self {
            code,
            error: error.into(),
            chosen: None,
            faults: Vec::new(),
            skill: Box::default(),
            rule: Box::default(),
        }
    }

    pub fn setting(error: impl Into<String>) -> Self {
        Self::new("invalid_setting", error)
    }

    pub fn adapter(error: impl Into<String>) -> Self {
        Self::new("invalid_adapter_settings", error)
    }
}

/// What Python takes `value` for in a condition.
#[must_use]
pub fn truthy(value: &Value) -> bool {
    match value {
        Value::Null => false,
        Value::Bool(flag) => *flag,
        Value::Number(number) => number.as_f64() != Some(0.0),
        Value::String(text) => !text.is_empty(),
        Value::Array(items) => !items.is_empty(),
        Value::Object(entries) => !entries.is_empty(),
    }
}
