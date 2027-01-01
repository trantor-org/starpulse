//! The one rule engine, once for the writer and for Python: a machine file read, checked against the schema, compiled
//! to its tables and run through events, and a write rule read from its binding and judged over a context's blocks.

mod condition;
mod described;
pub mod guard;
mod machine;
mod machines;
mod overlap;
pub mod pattern;
pub mod rules;
mod runner;
mod schema;
mod spelling;
mod yaml;

pub use condition::{Conditions, Field, Group, Subjects, same, strip, text, texts};
pub use described::{checked, compiled, read};
pub use machine::{Machine, Refused, State, Transition, Writer};
pub use machines::{Drawn, Link, Machines};
pub use overlap::{Overlap, overlap};
pub use runner::{Guard, enabled_events, send};
pub use spelling::{RESULT_FIELD, form};
