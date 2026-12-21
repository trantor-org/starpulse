//! The one writer of StarPulse's store while `serve` runs: it takes named, typed writes over the Unix socket `serve`
//! holds for it, makes each in one transaction and answers only once that has committed.

#![cfg(unix)]

mod activation;
mod adapters;
mod ask_rules;
mod board;
mod create;
mod criteria;
mod described;
mod docs;
mod entry;
mod events;
mod guard;
mod harness;
mod history;
mod judge;
mod links;
mod machine;
mod machines;
mod milestones;
mod notes;
mod pattern;
mod policies;
mod preferences;
mod pulls;
mod readable;
mod refusal;
mod rules;
mod runner;
mod runs;
mod save;
mod scheduler;
mod schema;
mod server;
mod sessions;
mod store;
mod task_write;
mod waits;
mod writes;
mod yaml;

pub use described::describe;
pub use judge::judge;
pub use refusal::Invalid;
pub use server::serve;
pub use store::{Answer, Lock, Reply, Store};
