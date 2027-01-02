//! A fixed value in any spelling: case is ignored, and each character that is not a letter or digit reads as `_`.

use serde_json::Value;

use crate::condition::Field;

/// Before a result's name, the field of a task or pull request that reads its verdict.
pub const RESULT_FIELD: &str = "checkResult.";

/// Whether `field` holds one of a fixed set of values, where every other field holds text that compares exactly.
pub(crate) fn fixed((subject, field): &Field) -> bool {
    matches!(
        (subject.as_str(), field.as_str()),
        (
            "task" | "task_before",
            "status"
                | "type"
                | "kind"
                | "model"
                | "effort"
                | "profile_model"
                | "tier"
                | "priority"
                | "impact"
                | "urgency"
                | "risk_state"
                | "stuck_lifts"
                | "requests",
        ) | ("added_dependency" | "dependency_link" | "workspace", "kind")
            | ("criterion", "kind" | "proof")
            | ("session", "state")
            | (
                "pull_request"
                    | "linked_pull_request"
                    | "added_pull_request"
                    | "referenced_pull_request",
                "state" | "checksVerdict" | "conflictVerdict",
            )
    ) || ((matches!(subject.as_str(), "task" | "task_before") || subject.ends_with("pull_request"))
        && field.starts_with(RESULT_FIELD))
}

/// The form two spellings of one value share.
#[must_use]
pub fn form(text: &str) -> String {
    text.replace(|letter: char| !letter.is_alphanumeric(), "_")
        .to_lowercase()
}

/// `value` with each text it holds respelled by `spell`.
fn respelled(value: &Value, spell: fn(&str) -> String) -> Value {
    match value {
        Value::String(text) => Value::String(spell(text)),
        Value::Array(items) => {
            Value::Array(items.iter().map(|item| respelled(item, spell)).collect())
        }
        other => other.clone(),
    }
}

/// `value` with each text it holds in its shared form.
pub(crate) fn formed(value: &Value) -> Value {
    respelled(value, form)
}

/// `value` as written, in its shared form and in that form's uppercase: the spellings a fixed-value field may hold it
/// in, which a pattern on the field tells apart.
pub(crate) fn spellings(value: &Value) -> [Value; 3] {
    let upper = respelled(value, |text| form(text).to_uppercase());
    [value.clone(), formed(value), upper]
}
