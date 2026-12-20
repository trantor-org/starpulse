//! The Run History and the rows folded from it: an entry is kept once in `run_history` and moves its `runs` and
//! `workflows` rows in the same transaction, as `starpulse.runs.model.run_fold` moves them. A column holds what the
//! Python write leaves in it, a JSON null included, so either may fold onto the other's rows.

use rusqlite::types::Value as Sql;
use rusqlite::{OptionalExtension, Row, Transaction, params};
use serde_json::{Map, Value, json};
use uuid::Uuid;

use crate::events;
use crate::scheduler::cell;
use crate::writes::{Stop, from_text, to_text};

/// One `runs:events` entry with its `instance`.
pub(crate) type Entry = Map<String, Value>;

/// The statuses of a run or step that is not over.
const UNSETTLED: [&str; 3] = ["not_started", "queued", "running"];
/// The run columns an entry's fact fills, by the entry's name for it, in the order `runs` is read and written.
const FACTS: [&str; 7] = [
    "task", "pr", "commit", "attempt", "failure", "url", "params",
];
const WORKFLOW_FACTS: [&str; 4] = ["schedule", "pool", "rerun", "start_url"];
/// 1000-01-01 and 10000-01-01: a time past either is stored as the nearest one a column holds.
const EARLIEST: f64 = -30_610_224_000.0;
const PAST_LATEST: f64 = 253_402_300_800.0;

/// Keep `entry` as `event_id` and fold it onto the rows it moves; an entry the history holds folds nothing again.
pub(crate) fn append(transaction: &Transaction, event_id: &str, entry: &Entry) -> Result<(), Stop> {
    let event = text(entry, "event")?;
    let instance = text(entry, "instance")?;
    let workflow = text(entry, "workflow")?;
    let at = required(entry, "time")?
        .as_f64()
        .ok_or_else(|| malformed("an entry's time is no number"))?;
    let run_id = sql(entry.get("run_id").unwrap_or(&Value::Null))?;
    let held = transaction
        .prepare_cached(
            "INSERT INTO run_history (id, seq, event_id, event, instance, workflow, run_id, occurred_on, payload) \
             VALUES (?1, (SELECT coalesce(max(seq), 0) + 1 FROM run_history), ?2, ?3, ?4, ?5, ?6, ?7, ?8) \
             ON CONFLICT (event_id) DO NOTHING",
        )?
        .execute(params![
            Uuid::now_v7().to_string(),
            event_id,
            event,
            instance,
            workflow,
            run_id,
            stored(transaction, at)?,
            to_text(entry),
        ])?;
    if held == 0 {
        return Ok(());
    }
    fold_workflow(transaction, instance, workflow, event, entry)?;
    if matches!(event, "StepStarted" | "StepFinished") {
        fold_run(transaction, instance, workflow, event, at, entry)?;
    }
    Ok(())
}

/// Append `entry` and queue its event for `runs:events`, unclaimed, for the drain to publish once committed; an event
/// the outbox still holds is not queued again.
pub(crate) fn publish(
    transaction: &Transaction,
    event_id: &str,
    entry: &Entry,
) -> Result<(), Stop> {
    append(transaction, event_id, entry)?;
    events::queue(transaction, "runs:events", event_id, entry)?;
    Ok(())
}

/// Append `instance`'s report `entries` once: none when the history holds its first. They are published to no one.
pub(crate) fn import(
    transaction: &Transaction,
    instance: &str,
    entries: &[Entry],
) -> Result<(), Stop> {
    let id = |number: usize| format!("import:{instance}:{number}");
    let imported = transaction
        .prepare_cached("SELECT 1 FROM run_history WHERE event_id = ?1")?
        .exists([id(0)])?;
    if !imported {
        for (number, entry) in entries.iter().enumerate() {
            append(transaction, &id(number), entry)?;
        }
    }
    Ok(())
}

/// A workflow's row once `entry` is folded: a Step event only makes sure the row exists, `WorkflowDeclared` resets what
/// it does not carry and `WorkflowChanged` keeps it. A row left as it was is not written.
fn fold_workflow(
    transaction: &Transaction,
    instance: &str,
    workflow: &str,
    event: &str,
    entry: &Entry,
) -> Result<(), Stop> {
    let held = transaction
        .prepare_cached(
            "SELECT schedule, pool, rerun, start_url FROM workflows WHERE instance = ?1 AND workflow = ?2",
        )?
        .query_row([instance, workflow], |row| {
            let rerun: Option<String> = row.get(2)?;
            Ok(object([
                ("schedule", from_text(0, &row.get::<_, String>(0)?)?),
                ("pool", Value::String(row.get(1)?)),
                ("rerun", rerun.map_or(Ok(Value::Null), |text| from_text(2, &text))?),
                ("start_url", Value::String(row.get(3)?)),
            ]))
        })
        .optional()?;
    let declared = event == "WorkflowDeclared";
    let mut row = match &held {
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
    if held.as_ref() == Some(&row) {
        return Ok(());
    }
    transaction
        .prepare_cached(
            "INSERT INTO workflows (id, instance, workflow, schedule, pool, rerun, start_url) \
             VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7) ON CONFLICT (instance, workflow) DO UPDATE SET \
             schedule = excluded.schedule, pool = excluded.pool, rerun = excluded.rerun, \
             start_url = excluded.start_url",
        )?
        .execute(params![
            id_of(&[instance, workflow]),
            instance,
            workflow,
            to_text(&row["schedule"]),
            sql(&row["pool"])?,
            to_text(&row["rerun"]),
            sql(&row["start_url"])?,
        ])?;
    Ok(())
}

/// A `runs` row as its columns hold it, its steps decoded.
struct Run {
    status: Sql,
    started_on: Sql,
    finished_on: Sql,
    facts: Vec<Sql>,
    raw: Sql,
    steps: Map<String, Value>,
}

impl Run {
    fn new() -> Self {
        let mut facts = vec![Sql::Null; FACTS.len()];
        facts[FACTS.len() - 1] = Sql::Text("null".to_owned()); // `params` is a JSON column
        Self {
            status: Sql::Text("not_started".to_owned()),
            started_on: Sql::Null,
            finished_on: Sql::Null,
            facts,
            raw: Sql::Null,
            steps: Map::new(),
        }
    }

    fn held(row: &Row) -> rusqlite::Result<Self> {
        Ok(Self {
            status: row.get(0)?,
            started_on: row.get(1)?,
            finished_on: row.get(2)?,
            facts: (3..3 + FACTS.len())
                .map(|column| row.get(column))
                .collect::<rusqlite::Result<_>>()?,
            raw: row.get(10)?,
            steps: from_text(11, &row.get::<_, String>(11)?)?,
        })
    }
}

/// A run's row once `entry` is folded. A run's own start never reopens one that has ended, so entries that arrive out
/// of order leave it ended; the engine's `raw` status is replaced whenever the status it explains is.
fn fold_run(
    transaction: &Transaction,
    instance: &str,
    workflow: &str,
    event: &str,
    at: f64,
    entry: &Entry,
) -> Result<(), Stop> {
    let run_id = text(entry, "run_id")?;
    let status = required(entry, "status")?;
    let mut run = transaction
        .prepare_cached(
            "SELECT status, started_on, finished_on, task, pr, commit_sha, attempt, failure, url, coalesce(params, 'null'), raw, \
             steps \
             FROM runs WHERE instance = ?1 AND workflow = ?2 AND run_id = ?3",
        )?
        .query_row([instance, workflow, run_id], Run::held)
        .optional()?
        .unwrap_or_else(Run::new);
    for (held, fact) in run.facts.iter_mut().zip(FACTS) {
        if let Some(value) = entry.get(fact) {
            *held = if fact == "params" {
                Sql::Text(to_text(value))
            } else {
                sql(value)?
            };
        }
    }
    let started = event == "StepStarted";
    let raw = sql(entry.get("raw").unwrap_or(&Value::Null))?;
    match entry.get("step").filter(|step| !step.is_null()) {
        Some(_) => fold_step(transaction, &mut run.steps, started, status, at, entry)?,
        None if !started => {
            run.status = sql(status)?;
            run.raw = raw;
            run.finished_on = Sql::Text(stored(transaction, at)?);
        }
        None => {
            if matches!(&run.status, Sql::Text(held) if UNSETTLED.contains(&held.as_str())) {
                run.status = sql(status)?;
                run.raw = raw;
            }
            if run.started_on == Sql::Null {
                run.started_on = Sql::Text(stored(transaction, at)?);
            }
        }
    }
    let [task, pr, commit, attempt, failure, url, params] = &run.facts[..] else {
        unreachable!("a run holds one value a fact");
    };
    transaction
        .prepare_cached(
            "INSERT INTO runs (id, instance, workflow, run_id, status, started_on, finished_on, task, pr, commit_sha, \
             attempt, failure, url, raw, params, steps) \
             VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?11, ?12, ?13, ?14, ?15, ?16) \
             ON CONFLICT (instance, workflow, run_id) DO UPDATE SET status = excluded.status, \
             started_on = excluded.started_on, finished_on = excluded.finished_on, task = excluded.task, \
             pr = excluded.pr, commit_sha = excluded.commit_sha, attempt = excluded.attempt, \
             failure = excluded.failure, url = excluded.url, raw = excluded.raw, params = excluded.params, \
             steps = excluded.steps",
        )?
        .execute(params![
            id_of(&[instance, workflow, run_id]),
            instance,
            workflow,
            run_id,
            run.status,
            run.started_on,
            run.finished_on,
            task,
            pr,
            commit,
            attempt,
            failure,
            url,
            run.raw,
            params,
            to_text(&run.steps),
        ])?;
    Ok(())
}

/// The step `entry` names once folded onto the run's `steps`; a late start never reopens a step that has ended.
fn fold_step(
    transaction: &Transaction,
    steps: &mut Map<String, Value>,
    started: bool,
    status: &Value,
    at: f64,
    entry: &Entry,
) -> Result<(), Stop> {
    let name = text(entry, "step")?;
    let mut step = match steps.get(name) {
        Some(Value::Object(held)) if !held.is_empty() => held.clone(),
        _ => object([
            ("depends", json!([])),
            ("status", json!("not_started")),
            ("started_at", Value::Null),
            ("finished_at", Value::Null),
        ]),
    };
    let timed = step.get("started_at").is_some_and(|at| !at.is_null());
    // an adapter times a step it no longer reads as current at its run's start, so a repeat of the status names no start
    let repeats = timed && step.get("status") == Some(status);
    let began = match entry.get("started") {
        Some(Value::Null) => None,
        Some(began) => Some(
            began
                .as_f64()
                .ok_or_else(|| malformed("a step's start is no number"))?,
        ),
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
            step.insert("started_at".to_owned(), iso(transaction, began)?);
        }
    } else {
        step.insert("status".to_owned(), status.clone());
        let raw = entry.get("raw").cloned().unwrap_or_default();
        step.insert("raw".to_owned(), raw);
        if let Some(began) = began {
            step.insert("started_at".to_owned(), iso(transaction, began)?);
        }
        if !started {
            step.insert("finished_at".to_owned(), iso(transaction, at)?);
        }
    }
    steps.insert(name.to_owned(), Value::Object(step));
    Ok(())
}

/// The whole seconds and microseconds of `at`, rounded as Python's `datetime.fromtimestamp` rounds them.
#[expect(
    clippy::cast_possible_truncation,
    clippy::cast_sign_loss,
    reason = "a time in range fits, and its microseconds are 0 to 999999"
)]
fn split(at: f64) -> (i64, u32) {
    let mut seconds = at.trunc();
    let mut micros = ((at - seconds) * 1e6).round_ties_even();
    if micros >= 1e6 {
        seconds += 1.0;
        micros -= 1e6;
    } else if micros < 0.0 {
        seconds -= 1.0;
        micros += 1e6;
    }
    (seconds as i64, micros as u32)
}

fn formatted(
    transaction: &Transaction,
    format: &str,
    seconds: i64,
) -> rusqlite::Result<Option<String>> {
    transaction
        .prepare_cached("SELECT strftime(?1, ?2, 'unixepoch')")?
        .query_row(params![format, seconds], |row| row.get(0))
}

/// `at` as a time column holds it.
pub(crate) fn stored(transaction: &Transaction, at: f64) -> Result<String, Stop> {
    if at >= PAST_LATEST {
        return Ok("9999-12-31 23:59:59.999999".to_owned());
    }
    let (seconds, micros) = split(at.max(EARLIEST));
    let whole = formatted(transaction, "%Y-%m-%d %H:%M:%S", seconds)?
        .ok_or_else(|| malformed("a time is out of range"))?;
    Ok(format!("{whole}.{micros:06}"))
}

/// `at` as a step holds it.
fn iso(transaction: &Transaction, at: f64) -> Result<Value, Stop> {
    formatted(transaction, "%Y-%m-%dT%H:%M:%SZ", split(at).0)?
        .map(Value::String)
        .ok_or_else(|| malformed("a time is out of range"))
}

/// A row's id is its key's UUID, so a refold rebuilds the same row.
fn id_of(key: &[&str]) -> String {
    let mut parts: Vec<String> = key.iter().map(|&part| part.to_owned()).collect();
    // A run id's own `/` must not read as a separator: workflow `a/b` run `c` is not workflow `a` run `b/c`.
    for run_id in parts.iter_mut().skip(2) {
        *run_id = run_id.replace('/', "\0");
    }
    Uuid::new_v5(&Uuid::NAMESPACE_URL, parts.join("/").as_bytes()).to_string()
}

fn object<const N: usize>(fields: [(&str, Value); N]) -> Map<String, Value> {
    fields
        .into_iter()
        .map(|(key, value)| (key.to_owned(), value))
        .collect()
}

fn malformed(reason: &str) -> Stop {
    Stop::Malformed(reason.to_owned())
}

fn required<'e>(entry: &'e Entry, key: &str) -> Result<&'e Value, Stop> {
    entry
        .get(key)
        .ok_or_else(|| Stop::Malformed(format!("an entry names no {key}")))
}

fn text<'e>(entry: &'e Entry, key: &str) -> Result<&'e str, Stop> {
    required(entry, key)?
        .as_str()
        .ok_or_else(|| Stop::Malformed(format!("an entry's {key} is no text")))
}

/// `value` as a column that is not JSON binds it, refusing what Python's driver refuses.
fn sql(value: &Value) -> Result<Sql, Stop> {
    if value.is_array() || value.is_object() || (value.is_u64() && value.as_i64().is_none()) {
        return Err(malformed("an entry holds a value no column keeps"));
    }
    Ok(cell(value))
}
