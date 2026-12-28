//! The write rules of the rows several contexts share, and Python's spelling of a value in a refusal's words.

use std::fmt::Write as _;

// Declared for their features alone (Cargo.toml).
use getrandom as _;
use hashbrown as _;
use indexmap as _;
use memchr as _;
use once_cell as _;
use regex_syntax as _;
use serde_json::Value;
use smallvec as _;
use uuid as _;

pub mod preferences;
pub mod task_values;

/// The state roles the write rules compare, as `contracts.values.state_values` declares them. A macro, so SQL text
/// built by `concat!` holds them too.
#[macro_export]
macro_rules! role {
    (initial) => {
        "initial"
    };
    (final) => {
        "final"
    };
    (working) => {
        "working"
    };
}

/// The machines that keep no history: their caller reads where they stand, and names the edge taken.
pub const STATE_ONLY: [&str; 2] = ["harness", "pr-checks"];
/// The run-keyed machines whose events are all kept; any other event with no task keeps only its latest state.
pub const RUN_TRAIL: [&str; 2] = ["alert-investigation", "dependency-update-review"];

/// `text` as Python's `repr` writes a string.
#[must_use]
pub fn quoted(text: &str) -> String {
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

/// `value` as Python's `repr` writes what JSON reads it into.
pub fn repr(value: &Value) -> String {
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
