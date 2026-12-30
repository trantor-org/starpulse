//! What entering a lane does to a task, whichever writer moves it.

use std::borrow::Cow;

use serde::Deserialize;
use serde_json::{Map, Value};
use starpulse_contracts::task_values::{effort_level, model_class};

use crate::refusal::truthy;
use crate::rules::strip;

/// On entering `lane`, a task with no `field` takes its matrix cell's.
#[derive(Clone, Deserialize)]
pub(crate) struct Effect {
    lane: String,
    field: String,
}

/// Whether `text` opens with the board's render approval `phrase`, in any case; a board with none approves nothing.
fn opens_with(text: &str, phrase: &str) -> bool {
    !phrase.is_empty()
        && strip(text)
            .to_lowercase()
            .starts_with(&phrase.to_lowercase())
}

fn approves_render(task: &Map<String, Value>, phrase: &str) -> bool {
    task.get("acceptance_criteria")
        .and_then(Value::as_array)
        .is_some_and(|criteria| {
            criteria
                .iter()
                .any(|text| text.as_str().is_some_and(|text| opens_with(text, phrase)))
        })
}

/// The `field` of the board's default cell for the task's `kind` and `size`, lifted by a render approval.
fn filled(task: &Map<String, Value>, matrix: &Value, field: &str, phrase: &str) -> Option<Value> {
    default_cell(task, matrix, phrase).get(field).cloned()
}

/// The board's default `model` and `effort` for the task's `kind` and `size`, lifted by a render approval; null when
/// the task or the matrix lacks them.
#[must_use]
pub fn default_cell(task: &Map<String, Value>, matrix: &Value, phrase: &str) -> Value {
    let named = |key: &str| {
        let value = task.get(key).filter(|value| truthy(value))?;
        Some(
            value
                .as_str()
                .map_or_else(|| value.to_string(), str::to_owned),
        )
    };
    let (Some(kind), Some(size)) = (named("kind"), named("size")) else {
        return Value::Null;
    };
    let cell = &matrix[kind][size];
    if cell["model"] == model_class::STANDARD && approves_render(task, phrase) {
        return serde_json::json!({ "model": model_class::DEEP, "effort": effort_level::HIGH });
    }
    cell.clone()
}

/// `front` once the effects of the lane it enters from `earlier` (none for a create), or of a render approval added in
/// it, have filled it. `key` reads the key a status or an effect's lane names; `criteria` are the written task's when
/// `front` does not hold them.
pub(crate) fn entered(
    effects: &[Effect],
    matrix: &Value,
    phrase: &str,
    front: &Map<String, Value>,
    earlier: Option<&Map<String, Value>>,
    key: &dyn Fn(&str) -> String,
    criteria: Option<&[Value]>,
) -> Map<String, Value> {
    let status = |task: &Map<String, Value>| {
        key(task
            .get("status")
            .and_then(Value::as_str)
            .unwrap_or_default())
    };
    let of = |lane: &str| {
        effects
            .iter()
            .filter(|effect| key(&effect.lane) == lane)
            .collect::<Vec<_>>()
    };
    let mut seen = Cow::Borrowed(front);
    if let Some(criteria) = criteria {
        seen.to_mut().insert(
            "acceptance_criteria".to_owned(),
            Value::from(criteria.to_vec()),
        );
    }
    let lane = status(front);
    let was = earlier.map(status);
    let mut written = front.clone();
    if let (Some(earlier), Some(was)) = (earlier, &was)
        && !of(was).is_empty()
        && approves_render(&seen, phrase)
        && !approves_render(earlier, phrase)
    {
        let mut plain = front.clone();
        plain.insert("acceptance_criteria".to_owned(), Value::Array(Vec::new()));
        let held = |task: &Map<String, Value>, field: &str| {
            task.get(field).filter(|value| !value.is_null()).cloned()
        };
        if of(&lane).iter().all(|effect| {
            let cell = filled(&plain, matrix, &effect.field, phrase);
            held(front, &effect.field) == cell && held(earlier, &effect.field) == cell
        }) {
            for effect in of(&lane) {
                let value = filled(&seen, matrix, &effect.field, phrase).unwrap_or_default();
                written.insert(effect.field.clone(), value);
            }
        }
    }
    if was.as_ref() != Some(&lane) {
        for effect in of(&lane) {
            if !written.get(&effect.field).is_some_and(truthy)
                && let Some(value) = filled(&seen, matrix, &effect.field, phrase)
            {
                written.insert(effect.field.clone(), value);
            }
        }
    }
    written
}
