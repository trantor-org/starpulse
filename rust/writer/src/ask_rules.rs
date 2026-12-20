//! `starpulse.board.model.ask_rules`: the rules a park's ask meets beyond its shape, judged on the task that asks.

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
/// The recommended (first) option opens with a board command: an optional label such as `(a)` or `A:`, then the verb.
static BOARD_COMMAND: LazyLock<Pattern> = LazyLock::new(|| {
    built(
        r"(?i)^\s*(?:\(?[a-z1-9]\)|[a-z1-9][.:])?\s*(?:recommended:?\s*)?(?:park|parking|file|filing|close|closing|re-?run|re-?running)\b(?!-)",
    )
});
/// A blocker naming a transient board or HTTP error, a refused connection, a missing CLI or a guard failure.
static TRANSIENT: LazyLock<Pattern> = LazyLock::new(|| {
    built(
        r"(?i)\b(?:answered|returned|status|HTTP(?:\s+Error)?)\s+(?:404|5\d\d)\b|\b5\d\d\s+(?:Service|Bad|Gateway|Internal)|connection\s+refused|failed\s+to\s+connect|command\s+not\s+found|\bguard\b[^.;]*\b(?:fail|exit|block|den(?:y|ie))",
    )
});
static ACCEPT_OR_SILENCE: LazyLock<Pattern> = LazyLock::new(|| {
    built(r"(?i)^\W*(?:accept|silence|leave it firing|let it (?:fire|keep firing))\b")
});

const REVIEW_REASON: &str = "only the task actor moves a task to Review, once its pull request is ready with green \
    checks: ready a green draft with `command_run` of `ready`, then leave the task In Progress for the actor; on \
    pending checks end the turn (the verdict resumes the task), on failing ones run `starpulse:fix-checks`, and with no \
    pull request yet run `starpulse:deliver`";
const COMMAND_REASON: &str = "an unattended task carries out a recommended board command instead of asking it \
    (AGENTS.md Autonomy): park on a red check another task owns with `board_incident` (name its `failure`), which files \
    the owner when none exists; on another task with `board_park` `until`, filing it Ready first; close a task whose fix \
    landed with `starpulse:deliver`; rerun or own a red check with `starpulse:fix-checks`. Ask only when the \
    recommended option is a design or scope choice";
const TRANSIENT_REASON: &str = "an unattended task never asks the operator about a transient error (a board or HTTP \
    404 or 5xx, a refused connection, a missing CLI, a guard failing closed; AGENTS.md Autonomy): retry the call once \
    it clears; if it persists, file the owner Ready `--type bug` with the error line and park the task --until-task \
    TASK-M on it";
const FIRING_REASON: &str = "a firing-alert task asks the operator only to accept the alert firing or to silence it: \
    ship the fix through `starpulse:deliver`, or file its fix tasks and end the task; park `--operator` only for a step \
    the operator alone takes, such as a credential or hardware fault";

fn found(pattern: &Pattern, value: &Value) -> Result<bool, String> {
    pattern.is_match(value.as_str().unwrap_or_default())
}

/// Why the first rule `ask` breaks for `task` (its `title`, `kind` and `mode`) refuses it, else None.
pub(crate) fn refusal(
    ask: &Value,
    task: &Map<String, Value>,
) -> Result<Option<&'static str>, String> {
    let text = |key: &str| task.get(key).and_then(Value::as_str).unwrap_or_default();
    let unattended = text("mode") == "unattended";
    let options = ask["options"].as_array().map_or(&[][..], Vec::as_slice);
    if found(&REVIEW_MOVE, &ask["question"])? && !found(&OR, &ask["question"])? {
        return Ok(Some(REVIEW_REASON));
    }
    // a decide task's ask is its decision, so it always stands
    if unattended
        && text("kind") != "decide"
        && let Some(first) = options.first()
        && found(&BOARD_COMMAND, first)?
    {
        return Ok(Some(COMMAND_REASON));
    }
    if unattended && found(&TRANSIENT, &ask["blocker"])? {
        return Ok(Some(TRANSIENT_REASON));
    }
    if found(&FIRING, &json!(text("title")))? {
        for option in options {
            if !found(&ACCEPT_OR_SILENCE, option)? {
                return Ok(None);
            }
        }
        return Ok(Some(FIRING_REASON));
    }
    Ok(None)
}
