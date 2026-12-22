//! The rules a park's ask meets beyond its shape, judged on the task that asks.

use std::sync::LazyLock;

use serde_json::{Map, Value, json};

use crate::pattern::Pattern;

fn built(source: &str) -> Pattern {
    Pattern::new(source).expect("a fixed pattern compiles")
}

static REVIEW_MOVE: LazyLock<Pattern> = LazyLock::new(|| {
    built(r"(?i)\b(?:move|moving|send|put)\b[^?]*\bto\s+(?:the\s+)?review\b[^?]*\?\s*$")
});
static FIRING: LazyLock<Pattern> = LazyLock::new(|| built(r"^Firing alert\b"));
static OR: LazyLock<Pattern> = LazyLock::new(|| built(r"(?i)\bor\b"));
static ACCEPT_OR_SILENCE: LazyLock<Pattern> = LazyLock::new(|| {
    built(r"(?i)^\W*(?:accept|silence|leave it firing|let it (?:fire|keep firing))\b")
});

const REVIEW_REASON: &str = "only the task actor moves a task to Review, once its pull request is ready with green \
    checks: ready a green draft with `command_run` of `ready`, then leave the task In Progress for the actor; on \
    pending checks end the turn (the verdict resumes the task), on failing ones run `starpulse:fix-checks`, and with no \
    pull request yet run `starpulse:deliver`";
const FIRING_REASON: &str = "a firing-alert task asks the operator only to accept the alert firing or to silence it: \
    ship the fix through `starpulse:deliver`, or file its fix tasks and end the task; park `--operator` only for a step \
    the operator alone takes, such as a credential or hardware fault";

fn found(pattern: &Pattern, value: &Value) -> Result<bool, String> {
    pattern.is_match(value.as_str().unwrap_or_default())
}

/// The field of the ask and why, for the first rule `ask` breaks for `task` (its `title`), else None.
pub fn refusal(
    ask: &Value,
    task: &Map<String, Value>,
) -> Result<Option<(&'static str, &'static str)>, String> {
    let text = |key: &str| task.get(key).and_then(Value::as_str).unwrap_or_default();
    let options = ask["options"].as_array().map_or(&[][..], Vec::as_slice);
    if found(&REVIEW_MOVE, &ask["question"])? && !found(&OR, &ask["question"])? {
        return Ok(Some(("question", REVIEW_REASON)));
    }
    if found(&FIRING, &json!(text("title")))? {
        for option in options {
            if !found(&ACCEPT_OR_SILENCE, option)? {
                return Ok(None);
            }
        }
        return Ok(Some(("options", FIRING_REASON)));
    }
    Ok(None)
}
