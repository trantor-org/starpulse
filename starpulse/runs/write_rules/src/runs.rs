//! The writer's Run History: an entry is kept once in `run_history` and moves its `runs` and `workflows` rows in the
//! same transaction, as `fold` moves them. A column holds what Python's own write leaves in it, a JSON null included,
//! so either may fold onto the other's rows.

use rusqlite::types::Value as Sql;
use rusqlite::{OptionalExtension, Row as SqlRow, Transaction, params, params_from_iter};
use serde_json::{Value, json};
use starpulse_engine::time::stored;
use starpulse_engine::{Stop, cell, from_text, to_text};
use uuid::Uuid;

use crate::fold::{Entry, Row, Rows, required, seconds, text};

/// The `runs` columns a fold reads and writes, in the order both statements name them.
const RUN: [&str; 12] = [
    "status",
    "started_on",
    "finished_on",
    "task",
    "pr",
    "commit_sha",
    "attempt",
    "failure",
    "url",
    "params",
    "raw",
    "steps",
];

/// Keep `entry` as `event_id` and fold it onto the rows it moves; an entry the history holds folds nothing again.
///
/// # Errors
///
/// The entry is malformed, or the store would not take it.
pub fn append(transaction: &Transaction, event_id: &str, entry: &Entry) -> Result<(), Stop> {
    let event = text(entry, "event").map_err(Stop::Malformed)?;
    let instance = text(entry, "instance").map_err(Stop::Malformed)?;
    let workflow = text(entry, "workflow").map_err(Stop::Malformed)?;
    let at = required(entry, "time")
        .and_then(seconds)
        .map_err(Stop::Malformed)?;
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
    let flow = [instance.to_owned(), workflow.to_owned()];
    let mut rows = Rows::default();
    let found = held_workflow(transaction, &flow)?;
    if let Some(row) = &found {
        rows.workflows.insert(flow.clone(), row.clone());
    }
    if matches!(event, "StepStarted" | "StepFinished") {
        let run_id = text(entry, "run_id").map_err(Stop::Malformed)?;
        let key = [instance, workflow, run_id].map(str::to_owned);
        if let Some(row) = held_run(transaction, &key)? {
            rows.runs.insert(key, row);
        }
    }
    rows.apply(entry).map_err(Stop::Malformed)?;
    // a step event leaves a workflow the store holds as it is
    let row = &rows.workflows[&flow];
    if found.as_ref() != Some(row) {
        save_workflow(transaction, &flow, row)?;
    }
    for (key, row) in &rows.runs {
        save_run(transaction, key, row)?;
    }
    Ok(())
}

/// Append `instance`'s report `entries` once: none when the history holds its first. They are published to no one.
///
/// # Errors
///
/// An entry is malformed, or the store would not take it.
pub fn import(transaction: &Transaction, instance: &str, entries: &[Entry]) -> Result<(), Stop> {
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

/// Keep `error` as why `instance` cannot be read (`kind`), or with `None` that it no longer does.
///
/// # Errors
///
/// The store would not take it, as a `kind` its table refuses.
pub fn put_error(
    transaction: &Transaction,
    instance: &str,
    kind: &str,
    error: Option<&str>,
) -> Result<(), Stop> {
    match error {
        None => transaction.execute(
            "DELETE FROM run_errors WHERE instance = ?1 AND kind = ?2",
            [instance, kind],
        )?,
        Some(error) => transaction.execute(
            "INSERT INTO run_errors (id, instance, kind, error) VALUES (?1, ?2, ?3, ?4) \
             ON CONFLICT (instance, kind) DO UPDATE SET error = excluded.error",
            params![Uuid::now_v7().to_string(), instance, kind, error],
        )?,
    };
    Ok(())
}

fn held_workflow(transaction: &Transaction, flow: &[String; 2]) -> Result<Option<Row>, Stop> {
    Ok(transaction
        .prepare_cached(
            "SELECT schedule, pool, rerun, start_url FROM workflows WHERE instance = ?1 AND workflow = ?2",
        )?
        .query_row(params_from_iter(flow), |row| {
            let rerun: Option<String> = row.get(2)?;
            let rerun = rerun.map_or(Ok(Value::Null), |text| from_text(2, &text))?;
            Ok(Row::from_iter([
                ("schedule".to_owned(), from_text(0, &row.get::<_, String>(0)?)?),
                ("pool".to_owned(), Value::String(row.get(1)?)),
                ("rerun".to_owned(), rerun),
                ("start_url".to_owned(), Value::String(row.get(3)?)),
            ]))
        })
        .optional()?)
}

fn save_workflow(transaction: &Transaction, flow: &[String; 2], row: &Row) -> Result<(), Stop> {
    let [instance, workflow] = flow;
    transaction
        .prepare_cached(
            "INSERT INTO workflows (id, instance, workflow, schedule, pool, rerun, start_url) \
             VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7) ON CONFLICT (instance, workflow) DO UPDATE SET \
             schedule = excluded.schedule, pool = excluded.pool, rerun = excluded.rerun, \
             start_url = excluded.start_url",
        )?
        .execute(params![
            id_of(flow),
            instance,
            workflow,
            to_text(&row["schedule"]),
            sql(&row["pool"])?,
            to_text(&row["rerun"]),
            sql(&row["start_url"])?,
        ])?;
    Ok(())
}

fn held_run(transaction: &Transaction, key: &[String; 3]) -> Result<Option<Row>, Stop> {
    Ok(transaction
        .prepare_cached(
            "SELECT status, started_on, finished_on, task, pr, commit_sha, attempt, failure, url, \
             coalesce(params, 'null'), raw, steps \
             FROM runs WHERE instance = ?1 AND workflow = ?2 AND run_id = ?3",
        )?
        .query_row(params_from_iter(key), run_row)
        .optional()?)
}

fn run_row(row: &SqlRow) -> rusqlite::Result<Row> {
    RUN.iter()
        .enumerate()
        .map(|(column, &name)| {
            let value = match row.get::<_, Sql>(column)? {
                Sql::Text(text) if matches!(name, "params" | "steps") => from_text(column, &text)?,
                Sql::Null => Value::Null,
                Sql::Integer(number) => json!(number),
                Sql::Real(number) => json!(number),
                Sql::Text(text) => Value::String(text),
                Sql::Blob(_) => {
                    return Err(rusqlite::Error::InvalidColumnType(
                        column,
                        name.to_owned(),
                        rusqlite::types::Type::Blob,
                    ));
                }
            };
            Ok((name.to_owned(), value))
        })
        .collect()
}

fn save_run(transaction: &Transaction, key: &[String; 3], row: &Row) -> Result<(), Stop> {
    let mut values = vec![Sql::Text(id_of(key))];
    values.extend(key.iter().cloned().map(Sql::Text));
    for name in RUN {
        let value = &row[name];
        values.push(match name {
            "params" | "steps" => Sql::Text(to_text(value)),
            // a time the store held stays as it is spelled; a new one is the entry's seconds
            "started_on" | "finished_on" => match value.as_f64() {
                Some(at) => Sql::Text(stored(transaction, at)?),
                None => sql(value)?,
            },
            _ => sql(value)?,
        });
    }
    transaction
        .prepare_cached(
            "INSERT INTO runs (id, instance, workflow, run_id, status, started_on, finished_on, task, pr, commit_sha, \
             attempt, failure, url, params, raw, steps) \
             VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?11, ?12, ?13, ?14, ?15, ?16) \
             ON CONFLICT (instance, workflow, run_id) DO UPDATE SET status = excluded.status, \
             started_on = excluded.started_on, finished_on = excluded.finished_on, task = excluded.task, \
             pr = excluded.pr, commit_sha = excluded.commit_sha, attempt = excluded.attempt, \
             failure = excluded.failure, url = excluded.url, params = excluded.params, raw = excluded.raw, \
             steps = excluded.steps",
        )?
        .execute(params_from_iter(values))?;
    Ok(())
}

/// A row's id is its key's UUID, so a refold rebuilds the same row.
fn id_of(key: &[String]) -> String {
    let mut parts = key.to_vec();
    // A run id's own `/` must not read as a separator: workflow `a/b` run `c` is not workflow `a` run `b/c`.
    for run_id in parts.iter_mut().skip(2) {
        *run_id = run_id.replace('/', "\0");
    }
    Uuid::new_v5(&Uuid::NAMESPACE_URL, parts.join("/").as_bytes()).to_string()
}

fn malformed(reason: &str) -> Stop {
    Stop::Malformed(reason.to_owned())
}

/// `value` as a column that is not JSON binds it, refusing what Python's driver refuses.
fn sql(value: &Value) -> Result<Sql, Stop> {
    if value.is_array() || value.is_object() || (value.is_u64() && value.as_i64().is_none()) {
        return Err(malformed("an entry holds a value no column keeps"));
    }
    Ok(cell(value))
}
