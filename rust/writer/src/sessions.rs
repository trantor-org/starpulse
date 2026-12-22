//! The task a session is bound to and what its Model requests spent: the twins of `event_log/session_tasks.py` (`bind`,
//! `ran`) and `history/adapters/outbound/stays.py` (`spend`). A spend write carries an id of its own, kept for a day, so
//! one the caller sends again after the writer went before answering adds nothing a second time.

use rusqlite::{OptionalExtension, Transaction, params};
use serde::Deserialize;
use uuid::Uuid;

use crate::runs::stored;
use crate::writes::Stop;

/// The newest dispatch a binding keeps: the session name it carried, the holder it replaced, whether it resumed a parked
/// session, and when.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Dispatch {
    #[serde(rename = "dispatch_name")]
    name: Option<String>,
    replaces: Option<String>,
    rebind: bool,
    #[serde(rename = "dispatched_on")]
    at: Option<f64>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Binding {
    harness: String,
    session: String,
    task: String,
    at: f64,
    reason: Option<String>,
    dispatch: Option<Dispatch>,
}

/// The model and effort that did most of a session's main-thread work.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Ran {
    harness: String,
    session: String,
    model: String,
    effort: Option<String>,
}

/// One Model step, or one compaction, of a task at a time.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Step {
    task: String,
    at: f64,
    model: String,
    effort: String,
    steps: i64,
    background: i64,
    compactions: i64,
    input: i64,
    output: i64,
    cache_read: i64,
    cache_write: i64,
    wte: f64,
    // The part of the totals above that was a session's opening step; a sender without them had none.
    #[serde(default)]
    opening_steps: i64,
    #[serde(default)]
    opening_input: i64,
    #[serde(default)]
    opening_output: i64,
    #[serde(default)]
    opening_cache_read: i64,
    #[serde(default)]
    opening_cache_write: i64,
    #[serde(default)]
    opening_wte: f64,
}

/// The UUID the task `key` names, the key itself for one no row holds.
fn uuid_of(transaction: &Transaction, key: &str) -> rusqlite::Result<String> {
    transaction.query_row(
        "SELECT coalesce((SELECT id FROM tasks WHERE key = ?1), ?1)",
        [key],
        |row| row.get(0),
    )
}

/// Bind the session to its task unless it is bound already; a dispatch is also the session's newest, which a session
/// bound to the same task takes in place of its last. A session keeps the first reason given.
pub(crate) fn bind(transaction: &Transaction, binding: &Binding) -> Result<(), Stop> {
    let task = uuid_of(transaction, &binding.task)?;
    let at = stored(transaction, binding.at)?;
    let Some(dispatch) = &binding.dispatch else {
        transaction
            .prepare_cached(
                "INSERT INTO session_tasks (id, harness, session, task_id, at, reason) \
                 VALUES (?1, ?2, ?3, ?4, ?5, ?6) ON CONFLICT DO NOTHING",
            )?
            .execute(params![
                Uuid::now_v7().to_string(),
                binding.harness,
                binding.session,
                task,
                at,
                binding.reason
            ])?;
        return Ok(());
    };
    let dispatched = dispatch.at.map(|at| stored(transaction, at)).transpose()?;
    transaction
        .prepare_cached(
            "INSERT INTO session_tasks \
             (id, harness, session, task_id, at, reason, dispatch_name, replaces, rebind, dispatched_on) \
             VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10) \
             ON CONFLICT (harness, session) DO UPDATE SET dispatch_name = excluded.dispatch_name, \
             replaces = excluded.replaces, rebind = excluded.rebind, dispatched_on = excluded.dispatched_on, \
             reason = coalesce(session_tasks.reason, excluded.reason) WHERE session_tasks.task_id = ?4",
        )?
        .execute(params![
            Uuid::now_v7().to_string(),
            binding.harness,
            binding.session,
            task,
            at,
            binding.reason,
            dispatch.name,
            dispatch.replaces,
            dispatch.rebind,
            dispatched
        ])?;
    Ok(())
}

/// Add each of `steps` to the event its task was at at its time, under its model and effort; one before the task's first
/// Stay is at no event and is dropped. `ran` is kept on its session's binding. Answers whether the write counted: false
/// for one whose `id` the store holds, which adds nothing.
pub(crate) fn spend(
    transaction: &Transaction,
    id: &str,
    steps: &[Step],
    ran: Option<&Ran>,
) -> Result<bool, Stop> {
    let fresh = transaction
        .prepare_cached(
            "INSERT INTO spend_writes (id, at) \
             VALUES (?1, strftime('%Y-%m-%d %H:%M:%f', 'now') || '000') ON CONFLICT DO NOTHING",
        )?
        .execute([id])?;
    if fresh == 0 {
        return Ok(false);
    }
    transaction.execute(
        "DELETE FROM spend_writes WHERE at < strftime('%Y-%m-%d %H:%M:%f', 'now', '-1 day') || '000'",
        [],
    )?;
    for step in steps {
        let at = stored(transaction, step.at)?;
        let task = uuid_of(transaction, &step.task)?;
        let event: Option<String> = transaction
            .prepare_cached(
                "SELECT id FROM machine_events WHERE task_id = ?1 AND state_id IS NOT NULL AND occurred_on <= ?2 \
                 ORDER BY occurred_on DESC, seq DESC LIMIT 1",
            )?
            .query_row(params![task, at], |row| row.get(0))
            .optional()?;
        let Some(event) = event else { continue };
        transaction
            .prepare_cached(
                "INSERT INTO task_spend (id, machine_event_id, model, effort, steps, background, input, output, \
                 cache_read, cache_write, compactions, wte, opening_steps, opening_input, opening_output, \
                 opening_cache_read, opening_cache_write, opening_wte) \
                 VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?11, ?12, ?13, ?14, ?15, ?16, ?17, ?18) \
                 ON CONFLICT (machine_event_id, model, effort) DO UPDATE SET steps = steps + excluded.steps, \
                 background = background + excluded.background, input = input + excluded.input, \
                 output = output + excluded.output, cache_read = cache_read + excluded.cache_read, \
                 cache_write = cache_write + excluded.cache_write, \
                 compactions = compactions + excluded.compactions, wte = wte + excluded.wte, \
                 opening_steps = opening_steps + excluded.opening_steps, \
                 opening_input = opening_input + excluded.opening_input, \
                 opening_output = opening_output + excluded.opening_output, \
                 opening_cache_read = opening_cache_read + excluded.opening_cache_read, \
                 opening_cache_write = opening_cache_write + excluded.opening_cache_write, \
                 opening_wte = opening_wte + excluded.opening_wte",
            )?
            .execute(params![
                Uuid::now_v7().to_string(),
                event,
                step.model,
                step.effort,
                step.steps,
                step.background,
                step.input,
                step.output,
                step.cache_read,
                step.cache_write,
                step.compactions,
                step.wte,
                step.opening_steps,
                step.opening_input,
                step.opening_output,
                step.opening_cache_read,
                step.opening_cache_write,
                step.opening_wte
            ])?;
    }
    if let Some(ran) = ran {
        transaction
            .prepare_cached(
                "UPDATE session_tasks SET model = ?3, effort = ?4 WHERE harness = ?1 AND session = ?2",
            )?
            .execute(params![ran.harness, ran.session, ran.model, ran.effort])?;
    }
    Ok(true)
}
