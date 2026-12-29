//! The Run read model's fold: what each `runs:events` entry leaves on its run and workflow rows. It opens no store:
//! a row is a map of its table's columns, a JSON column decoded and a time as the caller holds it, a new one as the
//! entry's epoch seconds.

use indexmap::IndexMap;
use serde_json::{Map, Value, json};
use starpulse_engine::time::iso_utc;
use starpulse_engine::values::run_status::{
    ABORTED, FAILED, NOT_STARTED, QUEUED, RUNNING, SKIPPED, SUCCEEDED,
};

/// One `runs:events` entry with its `instance`.
pub type Entry = Map<String, Value>;
pub type Row = Map<String, Value>;

/// The statuses of a run or step that is not over.
const UNSETTLED: [&str; 3] = [NOT_STARTED, QUEUED, RUNNING];
/// The run columns an entry's fact fills, by the entry's name for it and the column's.
const FACTS: [(&str, &str); 7] = [
    ("task", "task"),
    ("pr", "pr"),
    ("commit", "commit_sha"),
    ("attempt", "attempt"),
    ("failure", "failure"),
    ("url", "url"),
    ("params", "params"),
];
/// The run statuses as `RunStatus` declares them.
const STATUSES: [&str; 7] = [
    NOT_STARTED,
    QUEUED,
    RUNNING,
    SUCCEEDED,
    FAILED,
    SKIPPED,
    ABORTED,
];
const WORKFLOW_FACTS: [&str; 4] = ["schedule", "pool", "rerun", "start_url"];

/// The rows a fold reads and leaves, by their keys: `(instance, workflow, run_id)` and `(instance, workflow)`, in the
/// order they were first folded, which a refold inserts them in.
#[derive(Default)]
pub struct Rows {
    pub runs: IndexMap<[String; 3], Row>,
    pub workflows: IndexMap<[String; 2], Row>,
}

impl Rows {
    /// Fold `entry` onto the rows it moves.
    ///
    /// # Errors
    ///
    /// The entry lacks what its event needs.
    pub fn apply(&mut self, entry: &Entry) -> Result<(), String> {
        let event = text(entry, "event")?;
        let flow = [text(entry, "instance")?, text(entry, "workflow")?].map(str::to_owned);
        let row = fold_workflow(self.workflows.get(&flow), event, entry);
        self.workflows.insert(flow.clone(), row);
        if matches!(event, "StepStarted" | "StepFinished") {
            let [instance, workflow] = flow;
            let key = [instance, workflow, text(entry, "run_id")?.to_owned()];
            fold_run(self.runs.entry(key).or_insert_with(blank_run), event, entry)?;
        }
        Ok(())
    }
}

/// A workflow's row once `entry` is folded: a Step event only makes sure the row exists, `WorkflowDeclared` resets what
/// it does not carry and `WorkflowChanged` keeps it.
fn fold_workflow(held: Option<&Row>, event: &str, entry: &Entry) -> Row {
    let declared = event == "WorkflowDeclared";
    let mut row = match held {
        Some(row) if !declared => row.clone(),
        _ => object([
            ("schedule", json!([])),
            ("pool", json!("")),
            ("rerun", Value::Null),
            ("start_url", json!("")),
        ]),
    };
    if declared || event == "WorkflowChanged" {
        for key in WORKFLOW_FACTS {
            if let Some(value) = entry.get(key) {
                row.insert(key.to_owned(), value.clone());
            }
        }
    }
    row
}

fn blank_run() -> Row {
    let mut row = object([
        ("status", json!(NOT_STARTED)),
        ("started_on", Value::Null),
        ("finished_on", Value::Null),
    ]);
    row.extend(FACTS.map(|(_, column)| (column.to_owned(), Value::Null)));
    row.insert("raw".to_owned(), Value::Null);
    row.insert("steps".to_owned(), json!({}));
    row
}

/// Fold `entry` onto a run's row. A run's own start never reopens one that has ended, so entries that arrive out of
/// order leave it ended; the engine's `raw` status is replaced whenever the status it explains is.
fn fold_run(row: &mut Row, event: &str, entry: &Entry) -> Result<(), String> {
    let status = &declared(required(entry, "status")?);
    let at = required(entry, "time")?;
    for (fact, column) in FACTS {
        if let Some(value) = entry.get(fact) {
            row.insert(column.to_owned(), value.clone());
        }
    }
    let started = event == "StepStarted";
    let raw = entry.get("raw").cloned().unwrap_or_default();
    match entry.get("step").filter(|step| !step.is_null()) {
        Some(_) => {
            let Some(Value::Object(steps)) = row.get_mut("steps") else {
                return Err("a run's steps are no object".to_owned());
            };
            fold_step(steps, started, status, seconds(at)?, entry)?;
        }
        None if !started => {
            row.insert("status".to_owned(), status.clone());
            row.insert("raw".to_owned(), raw);
            row.insert("finished_on".to_owned(), at.clone());
        }
        None => {
            if row["status"]
                .as_str()
                .is_some_and(|held| UNSETTLED.contains(&held))
            {
                row.insert("status".to_owned(), status.clone());
                row.insert("raw".to_owned(), raw);
            }
            if row["started_on"].is_null() {
                row.insert("started_on".to_owned(), at.clone());
            }
        }
    }
    Ok(())
}

/// `status` as `STATUSES` declares it, in whichever case and punctuation the entry wrote it.
fn declared(status: &Value) -> Value {
    let form = |text: &str| {
        let plain = |c: char| if c.is_alphanumeric() { c } else { '_' };
        text.chars().map(plain).collect::<String>().to_lowercase()
    };
    // an entry nearly always names one as declared, which costs no allocation to tell
    let found = status
        .as_str()
        .filter(|said| !STATUSES.contains(said))
        .and_then(|said| STATUSES.iter().find(|each| form(each) == form(said)));
    found.map_or_else(|| status.clone(), |each| json!(each))
}

/// The step `entry` names once folded onto the run's `steps`; a late start never reopens a step that has ended.
fn fold_step(
    steps: &mut Map<String, Value>,
    started: bool,
    status: &Value,
    at: f64,
    entry: &Entry,
) -> Result<(), String> {
    let name = text(entry, "step")?;
    let mut step = match steps.get(name) {
        Some(Value::Object(held)) if !held.is_empty() => held.clone(),
        _ => object([
            ("depends", json!([])),
            ("status", json!(NOT_STARTED)),
            ("started_at", Value::Null),
            ("finished_at", Value::Null),
        ]),
    };
    let timed = step.get("started_at").is_some_and(|at| !at.is_null());
    // an adapter times a step it no longer reads as current at its run's start, so a repeat of the status names no start
    let repeats = timed && step.get("status") == Some(status);
    let began = match entry.get("started") {
        Some(Value::Null) => None,
        Some(began) => Some(seconds(began)?),
        None => (started && !repeats).then_some(at),
    };
    let ended = step
        .get("status")
        .and_then(Value::as_str)
        .is_none_or(|held| !UNSETTLED.contains(&held));
    if let Some(depends) = entry.get("depends") {
        step.insert("depends".to_owned(), depends.clone());
    }
    if started && ended {
        if let Some(began) = began.filter(|_| !timed) {
            step.insert("started_at".to_owned(), iso(began)?);
        }
    } else {
        step.insert("status".to_owned(), status.clone());
        let raw = entry.get("raw").cloned().unwrap_or_default();
        step.insert("raw".to_owned(), raw);
        if let Some(began) = began {
            step.insert("started_at".to_owned(), iso(began)?);
        }
        if !started {
            step.insert("finished_at".to_owned(), iso(at)?);
        }
    }
    steps.insert(name.to_owned(), Value::Object(step));
    Ok(())
}

/// `at` as a step holds it.
fn iso(at: f64) -> Result<Value, String> {
    iso_utc(at)
        .map(Value::String)
        .ok_or_else(|| "a time is out of range".to_owned())
}

fn object<const N: usize>(fields: [(&str, Value); N]) -> Map<String, Value> {
    fields
        .into_iter()
        .map(|(key, value)| (key.to_owned(), value))
        .collect()
}

pub(crate) fn seconds(value: &Value) -> Result<f64, String> {
    value
        .as_f64()
        .ok_or_else(|| "a time is no number".to_owned())
}

pub(crate) fn required<'e>(entry: &'e Entry, key: &str) -> Result<&'e Value, String> {
    entry
        .get(key)
        .ok_or_else(|| format!("an entry names no {key}"))
}

pub(crate) fn text<'e>(entry: &'e Entry, key: &str) -> Result<&'e str, String> {
    required(entry, key)?
        .as_str()
        .ok_or_else(|| format!("an entry's {key} is no text"))
}
