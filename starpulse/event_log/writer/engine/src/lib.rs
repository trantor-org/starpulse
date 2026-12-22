//! What the writer and the context crates share: the words of a refused write, why a write stopped, and a time as a
//! column holds it.

pub mod refusal;
pub mod time;

use refusal::Invalid;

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
