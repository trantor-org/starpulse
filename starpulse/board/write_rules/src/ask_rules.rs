//! The rule a park's ask meets beyond its shape.

use std::sync::LazyLock;

use serde_json::Value;

use crate::pattern::Pattern;

fn built(source: &str) -> Pattern {
    Pattern::new(source).expect("a fixed pattern compiles")
}

static REVIEW_MOVE: LazyLock<Pattern> = LazyLock::new(|| {
    built(r"(?i)\b(?:move|moving|send|put)\b[^?]*\bto\s+(?:the\s+)?review\b[^?]*\?\s*$")
});
static OR: LazyLock<Pattern> = LazyLock::new(|| built(r"(?i)\bor\b"));

const REVIEW_REASON: &str = "only the task actor moves a task to Review, once its pull request is ready with green \
    checks: ready a green draft with `command_run` of `ready`, then leave the task In Progress for the actor; on \
    pending checks end the turn (the verdict resumes the task), on failing ones run `starpulse:fix-checks`, and with no \
    pull request yet run `starpulse:deliver`";

fn found(pattern: &Pattern, value: &Value) -> Result<bool, String> {
    pattern.is_match(value.as_str().unwrap_or_default())
}

/// The field of the ask and why, when `ask` asks the operator to move a task to Review, else None.
pub fn refusal(ask: &Value) -> Result<Option<(&'static str, &'static str)>, String> {
    if found(&REVIEW_MOVE, &ask["question"])? && !found(&OR, &ask["question"])? {
        return Ok(Some(("question", REVIEW_REASON)));
    }
    Ok(None)
}
