//! The one writer of StarPulse's store while `serve` runs: it takes named, typed writes over the Unix socket `serve`
//! holds for it, makes each in one transaction and answers only once that has committed.

#![cfg(unix)]

use starpulse_board::{
    activation, actor_history, board, check_results, create, docs, edit, links, loaded, milestones,
    notes, pattern, policies, policy_writes, roles, task_lists, task_write, workspaces,
};
use starpulse_engine::refusal;
use starpulse_harness::harness;
use starpulse_runs::runs;
use starpulse_scheduler::scheduler;

mod adapters;
mod declared;
mod events;
mod history;
mod judge;
mod machines;
mod norms;
mod preferences;
mod relay;
mod server;
mod store;
mod upkeep;
mod writes;

pub use judge::judge;
pub use relay::Relay;
pub use server::serve;
pub use starpulse_engine::refusal::Invalid;
pub use store::{Answer, Lock, Reply, Store, Timed};
