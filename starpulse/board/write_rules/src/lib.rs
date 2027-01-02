//! The Board's write rules: what judges a task write, the reads of the store it judges one over, and the rows a task,
//! milestone, doc or policy write leaves.

use starpulse_engine::refusal;
pub use starpulse_machine::pattern;

pub mod activation;
pub mod actor_history;
pub mod ask_rules;
pub mod board;
mod card;
pub mod check_results;
pub mod create;
pub mod criteria;
mod criterion_rows;
pub mod docs;
pub mod edit;
pub mod entry;
pub mod event_log;
pub mod guard;
mod holds;
pub mod links;
pub mod listed;
pub mod loaded;
pub mod milestones;
pub mod moving;
pub mod notes;
pub mod overlaps;
pub mod park;
pub mod policies;
pub mod policy_checks;
pub mod policy_writes;
mod relations;
pub mod reopening;
pub mod request;
pub mod roles;
pub mod rules;
pub mod save;
pub mod sections;
pub mod task_lists;
pub mod task_write;
mod waits;
pub mod workspaces;
