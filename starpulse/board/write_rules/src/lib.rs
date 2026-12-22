//! The Board's write rules: what judges a task write, and the reads of the store it judges one over.

use starpulse_engine::refusal;

pub mod ask_rules;
pub mod board;
pub mod criteria;
pub mod entry;
pub mod guard;
pub mod links;
pub mod pattern;
pub mod readable;
pub mod rules;
pub mod task_write;
