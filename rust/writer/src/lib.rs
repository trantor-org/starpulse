//! The one writer of StarPulse's store while `serve` runs: it takes named, typed writes over the Unix socket `serve`
//! holds for it, makes each in one transaction and answers only once that has committed.

#![cfg(unix)]

use starpulse_board::{board, guard, links, pattern, task_write};
use starpulse_engine::refusal;
use starpulse_harness::harness;
use starpulse_runs::runs;
use starpulse_scheduler::scheduler;

mod activation;
mod adapters;
mod create;
mod criterion_rows;
mod described;
mod docs;
mod events;
mod history;
mod judge;
mod machine;
mod machines;
mod milestones;
mod notes;
mod policies;
mod preferences;
mod relay;
mod runner;
mod save;
mod schema;
mod server;
mod store;
mod upkeep;
mod waits;
mod writes;
mod yaml;

pub use described::describe;
pub use judge::judge;
pub use relay::Relay;
pub use server::serve;
pub use starpulse_engine::refusal::Invalid;
pub use store::{Answer, Lock, Reply, Store, Timed};
