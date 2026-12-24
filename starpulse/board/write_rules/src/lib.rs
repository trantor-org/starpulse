//! The Board's write rules: what judges a task write, the reads of the store it judges one over, and the rows a task
//! or milestone write leaves.

use starpulse_engine::refusal;

pub mod ask_rules;
pub mod board;
pub mod create;
pub mod criteria;
mod criterion_rows;
pub mod edit;
pub mod entry;
pub mod event_log;
pub mod guard;
pub mod links;
pub mod loaded;
pub mod milestones;
pub mod notes;
pub mod pattern;
pub mod readable;
pub mod rules;
pub mod save;
pub mod task_write;
mod waits;
