//! What the writer and the context crates share: the words of a refused write, why a write stopped, who holds a task,
//! and a value, a time or a JSON value as a column holds it.

pub mod holder;
mod json;
pub mod outbox;
pub mod pull_values;
pub mod refusal;
mod rows;
pub mod state_changes;
mod store;
pub mod time;
pub mod values;

pub use json::{cell, from_text, to_text};
pub use rows::{declare_state, machine_id, upsert};
pub use store::{Row, Store, Value};

use refusal::Invalid;
use serde_json::Value as Json;

/// The UUID of the row whose key is `?1`, else `?1` itself, the name of a task no row holds.
pub const NAMED: &str = "coalesce((SELECT id FROM tasks WHERE \"key\" = ?1), ?1)";

/// An entry's `time`, a number or its text, in epoch seconds.
#[must_use]
pub fn seconds(time: &Json) -> Option<f64> {
    match time {
        Json::String(text) => text.trim().parse().ok(),
        time => time.as_f64(),
    }
}

/// Why a write was not made.
pub enum Stop {
    Malformed(String),
    Invalid(Invalid),
    Store(rusqlite::Error),
}

impl From<Invalid> for Stop {
    fn from(invalid: Invalid) -> Self {
        Self::Invalid(invalid)
    }
}

impl From<rusqlite::Error> for Stop {
    fn from(error: rusqlite::Error) -> Self {
        Self::Store(error)
    }
}
