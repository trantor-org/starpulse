//! The registry of a context's blocks: the subjects its rules read, each with how the context reads one. A rule's
//! condition is the shared blocks over these subjects.

use serde_json::Value;

use crate::Group;

/// The compiled condition of a rule, refused when it reads a subject `blocks` does not register: a misspelled one would
/// never refuse.
///
/// # Errors
///
/// Why `document` is no condition, or which subject it reads that no block holds.
pub fn condition<R>(blocks: &[(&str, R)], document: &Value, place: &str) -> Result<Group, String> {
    let group = Group::new(document).map_err(|why| format!("{place}: {why}"))?;
    let unknown = group
        .reads()
        .iter()
        .find(|(subject, _)| block(blocks, subject).is_none());
    match unknown {
        Some((subject, _)) => {
            let known: Vec<&str> = blocks.iter().map(|(name, _)| *name).collect();
            Err(format!(
                "{place}: {subject} is no subject of a write; known: {}",
                known.join(", ")
            ))
        }
        None => Ok(group),
    }
}

/// How `blocks` reads `subject`, none where no block holds it.
#[must_use]
pub fn block<'b, R>(blocks: &'b [(&str, R)], subject: &str) -> Option<&'b R> {
    blocks
        .iter()
        .find(|(name, _)| *name == subject)
        .map(|(_, read)| read)
}
