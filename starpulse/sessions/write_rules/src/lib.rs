//! The task a session is bound to and what its Model requests spent. The writer and Python (`sessions/verdicts`) both
//! write them through here: the caller's `Store` runs each statement on its own connection, so this crate opens no store.
//! The writer keeps each spend write's id for a day, so one sent to it again adds nothing a second time.

pub use rusqlite::types::Value;
use serde::{Deserialize, Serialize};
pub use starpulse_engine::holder::SessionStore as Store;
use starpulse_engine::holder::{NOW, end_sql, hold, uuid_of};
use starpulse_engine::values::session_state::{ENDED, STOPPED, WORKING};
use starpulse_engine::{time, to_text};
use uuid::Uuid;

/// The newest dispatch a binding keeps: the session name it carried, the holder it replaced, whether it resumed a parked
/// session, and when.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Dispatch {
    #[serde(rename = "dispatch_name")]
    name: Option<String>,
    replaces: Option<String>,
    rebind: bool,
    #[serde(rename = "dispatched_on")]
    at: Option<f64>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Binding {
    harness: String,
    session: String,
    task: String,
    at: f64,
    reason: Option<String>,
    dispatch: Option<Dispatch>,
    /// The issued id whose row lists `session`, the harness's own id for it: no row of its own is made.
    #[serde(default)]
    under: Option<String>,
    /// The harness's account the session was launched on; a later binding that names none keeps it.
    #[serde(default)]
    account: Option<String>,
    /// The multiplexer adapter and handle a launch opened the session through, set as its row is made.
    #[serde(default)]
    terminal: Option<String>,
    /// The model and effort it was launched on, in its harness's terms.
    #[serde(default)]
    model: Option<String>,
    #[serde(default)]
    effort: Option<String>,
}

/// The model and effort a session is seen to run on at `at`; a field not seen is left as it is.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Change {
    harness: String,
    session: String,
    model: Option<String>,
    effort: Option<String>,
    reason: String,
    at: f64,
    /// A change a caller asked for, as its session is restarted on it: no time of the row refuses it.
    #[serde(default)]
    asked: bool,
    /// A start that reopens the session's row: its reason is appended to the history though the pair is the same, and no
    /// time or end of the row refuses it.
    #[serde(default)]
    started: bool,
}

/// What a session row holds of its pair.
#[derive(Deserialize)]
struct Held {
    id: String,
    task: String,
    model: Option<String>,
    effort: Option<String>,
    reason: Option<String>,
    ended: bool,
    ended_on: Option<String>,
    changed_on: Option<String>,
}

/// One Model step, or one compaction, of a task at a time.
#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Step {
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
    // The part that was building steps (history.model.ledger); a sender without them had none.
    #[serde(default)]
    building_steps: i64,
    #[serde(default)]
    building_input: i64,
    #[serde(default)]
    building_output: i64,
    #[serde(default)]
    building_cache_read: i64,
    #[serde(default)]
    building_cache_write: i64,
    #[serde(default)]
    building_wte: f64,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Spend {
    /// Names the write, so one made again counts once.
    id: String,
    steps: Vec<Step>,
}

/// A step at the event its task was at, as the insert reads it.
#[derive(Serialize)]
struct Row<'a> {
    id: String,
    machine_event_id: String,
    #[serde(flatten)]
    step: &'a Step,
}

fn text(value: &str) -> Value {
    Value::Text(value.to_owned())
}

/// `at` as a time column holds it.
fn stored<S: Store>(store: &S, at: f64) -> Result<String, S::Error> {
    time::stored_with(at, |seconds| {
        store.text(
            "SELECT strftime('%Y-%m-%d %H:%M:%S', ?1, 'unixepoch')",
            &[Value::Integer(seconds)],
        )
    })
}

/// The session row of `session`, by the id it was issued or one it lists.
fn held<S: Store>(store: &S, harness: &str, session: &str) -> Result<Option<Held>, S::Error> {
    let found = store.text(
        &format!(
            "SELECT json_object('id', id, 'task', task_id, 'model', model, 'effort', effort, 'reason', reason, \
             'ended', json(iif(state = '{ENDED}', 'true', 'false')), 'ended_on', ended_on, \
             'changed_on', (SELECT max(c.at) FROM session_profile_history c WHERE c.session_id = session_tasks.id)) \
             FROM session_tasks WHERE harness = ?1 AND (session = ?2 OR (harness_ids IS NOT NULL \
             AND EXISTS (SELECT 1 FROM json_each(harness_ids) WHERE value = ?2))) ORDER BY session = ?2 DESC LIMIT 1"
        ),
        &[text(harness), text(session)],
    )?;
    Ok(found.and_then(|row| serde_json::from_str(&row).ok()))
}

/// A model id without the context-window suffix a harness may add (`[1m]`).
fn base(model: &str) -> &str {
    model.split('[').next().unwrap_or(model)
}

/// Whether `alias` is a family alias (`opus`) that the full id `model` is one of.
fn names(alias: &str, model: &str) -> bool {
    !alias.contains('-')
        && model.contains('-')
        && base(model).split('-').any(|part| part == base(alias))
}

/// Whether two ids name one model: a context-window suffix is no difference, and a family alias (`opus`) is the same
/// model as a full id of that family.
#[must_use]
pub fn same_model(one: &str, other: &str) -> bool {
    base(one) == base(other) || names(one, other) || names(other, one)
}

/// What `row` holds once it is seen on `model` and `effort`: a field not seen stays, and a full id stays over its alias.
fn seen(row: &Held, model: Option<&str>, effort: Option<&str>) -> (Option<String>, Option<String>) {
    let model = match (row.model.as_deref(), model) {
        (Some(kept), Some(new)) if names(new, kept) => Some(kept),
        (kept, new) => new.or(kept),
    };
    let effort = effort.or(row.effort.as_deref());
    (model.map(str::to_owned), effort.map(str::to_owned))
}

/// Whether `model` or `effort` differs from what `row` already knows.
fn differs(row: &Held, model: Option<&str>, effort: Option<&str>) -> bool {
    let model =
        matches!((row.model.as_deref(), model), (Some(kept), Some(new)) if !same_model(kept, new));
    let effort = matches!((row.effort.as_deref(), effort), (Some(kept), Some(new)) if kept != new);
    model || effort
}

fn append<S: Store>(
    store: &S,
    row: &Held,
    pair: &(Option<String>, Option<String>),
    at: Value,
    reason: &str,
) -> Result<(), S::Error> {
    store.run(
        "INSERT INTO session_profile_history \
         (id, session_id, previous_model, previous_effort, model, effort, at, reason) \
         VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8)",
        &[
            Value::Text(Uuid::now_v7().to_string()),
            text(&row.id),
            row.model.clone().into(),
            row.effort.clone().into(),
            pair.0.clone().into(),
            pair.1.clone().into(),
            at,
            text(reason),
        ],
    )?;
    Ok(())
}

fn hold_pair<S: Store>(
    store: &S,
    row: &Held,
    pair: &(Option<String>, Option<String>),
) -> Result<(), S::Error> {
    // `profile_seq` moves with each change of a pair, so the session stream is woken for it
    store.run(
        "UPDATE session_tasks SET model = ?2, effort = ?3, \
         profile_seq = (SELECT coalesce(max(profile_seq), 0) + 1 FROM session_tasks) \
         WHERE id = ?1 AND (model IS NOT ?2 OR effort IS NOT ?3)",
        &[text(&row.id), pair.0.clone().into(), pair.1.clone().into()],
    )?;
    Ok(())
}

/// Note that a session is seen on a model and effort: a field that differs from what its row knows is appended to its
/// history with the reason and becomes its current pair, and one the row did not know is filled with no history. A
/// session with no row, a sight older than the row's last change and one from after the row ended change nothing. A
/// start that reopens the row appends its reason whatever the pair. It answers the session's task when its pair
/// changed. The caller's connection is inside a transaction.
///
/// # Errors
/// When the caller's store cannot run a statement.
pub fn change<S: Store>(store: &S, change: &Change) -> Result<Option<String>, S::Error> {
    let Some(row) = held(store, &change.harness, &change.session)? else {
        return Ok(None);
    };
    let at = stored(store, change.at)?;
    let sighted = !(change.asked || change.started);
    if sighted && row.ended && row.ended_on.as_ref().is_none_or(|ended| &at > ended) {
        return Ok(None);
    }
    if sighted && row.changed_on.as_ref().is_some_and(|last| &at < last) {
        return Ok(None);
    }
    let (model, effort) = (change.model.as_deref(), change.effort.as_deref());
    let pair = seen(&row, model, effort);
    // a row with no reason yet keeps the start's as its own, as a dispatch does
    if differs(&row, model, effort) || change.started && row.reason.is_some() {
        append(store, &row, &pair, Value::Text(at), &change.reason)?;
    }
    if change.started {
        store.run(
            "UPDATE session_tasks SET reason = coalesce(reason, ?2) WHERE id = ?1",
            &[text(&row.id), text(&change.reason)],
        )?;
    }
    if pair == (row.model.clone(), row.effort.clone()) {
        return Ok(None);
    }
    hold_pair(store, &row, &pair)?;
    // the task's card draws its session's pair, so its readers are sent the task again
    store.run(
        "UPDATE tasks SET version = version + 1, seq = (SELECT max(seq) FROM tasks) + 1 WHERE id = ?1",
        &[text(&row.task)],
    )?;
    Ok(Some(row.task))
}

/// Bind the session to its task unless it is bound already; a dispatch is also the session's newest, which a session
/// bound to the same task takes in place of its last. A session keeps the first reason given. A task has one live
/// session: a rebind, or a dispatch that replaces its session, moves it unless it is newer; any other binding is live
/// only when no other is, so a dispatch the task actor refuses takes nothing from the holder. A binding `under` an issued id only lists the session on that row, and a later binding of a listed id is
/// that row's.
///
/// # Errors
/// When the caller's store cannot run a statement.
pub fn bind<S: Store>(store: &S, binding: &Binding) -> Result<(), S::Error> {
    let harness = text(&binding.harness);
    if let Some(issued) = &binding.under {
        store.run(
            "UPDATE session_tasks SET harness_ids = json_insert(coalesce(harness_ids, '[]'), '$[#]', ?2) \
             WHERE harness = ?1 AND session = ?3 \
             AND NOT EXISTS (SELECT 1 FROM json_each(coalesce(harness_ids, '[]')) WHERE value = ?2)",
            &[harness, text(&binding.session), text(issued)],
        )?;
        return Ok(());
    }
    let listing = store.text(
        "SELECT session FROM session_tasks WHERE harness = ?1 AND (session = ?2 OR (harness_ids IS NOT NULL \
         AND EXISTS (SELECT 1 FROM json_each(harness_ids) WHERE value = ?2))) ORDER BY session = ?2 DESC LIMIT 1",
        &[harness.clone(), text(&binding.session)],
    )?;
    let session = text(listing.as_deref().unwrap_or(&binding.session));
    let task = uuid_of(store, &binding.task)?;
    let kept = held(
        store,
        &binding.harness,
        listing.as_deref().unwrap_or(&binding.session),
    )?;
    if kept
        .as_ref()
        .is_some_and(|kept| binding.dispatch.is_none() || kept.task != task)
    {
        return Ok(());
    }
    let at = stored(store, binding.at)?;
    let dispatch = binding.dispatch.as_ref();
    let dispatched = match dispatch.and_then(|dispatch| dispatch.at) {
        Some(dispatched) => Some(stored(store, dispatched)?),
        None => None,
    };
    let since = Value::Text(dispatched.clone().unwrap_or_else(|| at.clone()));
    let others = [Value::Text(task.clone()), harness.clone(), session.clone()];
    let outranked = match dispatch {
        Some(dispatch) => {
            let moving = [
                &others[..],
                &[
                    since.clone(),
                    dispatch.rebind.into(),
                    dispatch.replaces.clone().into(),
                ],
            ]
            .concat();
            store.text(
                &format!(
                    "SELECT id FROM session_tasks WHERE task_id = ?1 AND state <> '{ENDED}' \
                     AND NOT (harness = ?2 AND session = ?3) \
                     AND (coalesce(dispatched_on, at, '') > ?4 OR NOT (?5 OR session IS ?6))"
                ),
                &moving,
            )?
        }
        None => store.text(
            &format!(
                "SELECT id FROM session_tasks WHERE task_id = ?1 AND state <> '{ENDED}' \
                 AND NOT (harness = ?2 AND session = ?3)"
            ),
            &others,
        )?,
    };
    let (state, ended, dispatched) = if outranked.is_some() {
        // a row bound ended keeps its own time, stepped past the ends the task's other rows have; its dispatch time
        // steps with it, as an end at the dispatch time says the row was bound ended
        let free = store.text(
            "WITH RECURSIVE free(at) AS (SELECT ?2 UNION ALL \
             SELECT strftime('%Y-%m-%d %H:%M:%f', free.at, '+0.001 seconds') || '000' FROM free \
             WHERE EXISTS (SELECT 1 FROM session_tasks WHERE task_id = ?1 AND ended_on = free.at \
             AND NOT (harness = ?3 AND session = ?4))) SELECT max(at) FROM free",
            &[
                Value::Text(task.clone()),
                since.clone(),
                harness.clone(),
                session.clone(),
            ],
        )?;
        let ended = free.map_or_else(|| since.clone(), Value::Text);
        let dispatched = dispatched.map(|_| ended.clone());
        (ENDED, ended, dispatched)
    } else {
        store.run(
            &format!(
                "UPDATE session_tasks SET state = '{ENDED}', ended_on = {end} \
                 WHERE task_id = ?1 AND state <> '{ENDED}' AND NOT (harness = ?2 AND session = ?3)",
                end = end_sql("?4")
            ),
            &[&others[..], std::slice::from_ref(&since)].concat(),
        )?;
        (WORKING, Value::Null, dispatched.map(Value::Text))
    };
    // a dispatch that reuses the session's row keeps what it says of the start in the row's history
    if let Some(row) = &kept {
        let (model, effort) = (binding.model.as_deref(), binding.effort.as_deref());
        let pair = seen(row, model, effort);
        let reason = binding
            .reason
            .as_deref()
            .filter(|reason| row.reason.as_deref() != Some(reason));
        if differs(row, model, effort) || reason.is_some() && row.reason.is_some() {
            let reason = reason
                .or(binding.reason.as_deref())
                .unwrap_or("unspecified");
            append(store, row, &pair, since.clone(), reason)?;
        }
        hold_pair(store, row, &pair)?;
    }
    store.run(
        "INSERT INTO session_tasks \
         (id, harness, session, task_id, at, reason, state, ended_on, dispatch_name, replaces, rebind, dispatched_on, \
         account, terminal, model, effort) \
         VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?11, ?12, ?13, ?14, ?15, ?16) \
         ON CONFLICT (harness, session) DO UPDATE SET dispatch_name = excluded.dispatch_name, \
         replaces = excluded.replaces, rebind = excluded.rebind, dispatched_on = excluded.dispatched_on, \
         state = excluded.state, ended_on = excluded.ended_on, settled_on = NULL, \
         reason = coalesce(session_tasks.reason, excluded.reason)",
        &[
            Value::Text(Uuid::now_v7().to_string()),
            harness,
            session,
            Value::Text(task),
            Value::Text(at),
            binding
                .reason
                .clone()
                .or_else(|| dispatch.map(|_| "claim".to_owned()))
                .into(),
            text(state),
            ended,
            dispatch.and_then(|dispatch| dispatch.name.clone()).into(),
            dispatch
                .and_then(|dispatch| dispatch.replaces.clone())
                .into(),
            dispatch.map(|dispatch| dispatch.rebind).into(),
            dispatched.unwrap_or(Value::Null),
            binding.account.clone().into(),
            binding.terminal.clone().into(),
            binding.model.clone().into(),
            binding.effort.clone().into(),
        ],
    )?;
    Ok(())
}

/// What the task actor alone knows of a task's sessions: the live one was nudged at `nudged`, the task let go of the
/// holder `released`, or accepted `taken` as its holder. With none, it let go of the holder whose session had stopped.
/// `claimed` is `hold`, for a claim an Event records.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Mark {
    task: String,
    nudged: Option<f64>,
    #[serde(default)]
    released: Option<String>,
    #[serde(default)]
    taken: Option<String>,
    #[serde(default)]
    claimed: Option<String>,
}

/// Note a nudge on the task's live row, end the rows of a released holder, or make an accepted one's row the live one.
///
/// # Errors
/// When the caller's store cannot run a statement.
pub fn mark<S: Store>(store: &S, mark: &Mark) -> Result<(), S::Error> {
    if let Some(session) = &mark.claimed {
        hold(store, &mark.task, session)?;
        return Ok(());
    }
    let task = Value::Text(uuid_of(store, &mark.task)?);
    if let Some(at) = mark.nudged {
        store.run(
            &format!(
                "UPDATE session_tasks SET nudged_on = ?2 WHERE task_id = ?1 AND state <> '{ENDED}'"
            ),
            &[task, Value::Text(stored(store, at)?)],
        )?;
    } else if let Some(session) = &mark.taken {
        let taken = [task, text(session)];
        // the others end first: a task has at most one live row. A session with no row leaves them as they are
        store.run(
            &format!(
                "UPDATE session_tasks SET state = '{ENDED}', ended_on = {end} \
                 WHERE task_id = ?1 AND state <> '{ENDED}' AND session <> ?2 \
                 AND EXISTS (SELECT 1 FROM session_tasks WHERE task_id = ?1 AND session = ?2)",
                end = end_sql(NOW)
            ),
            &taken,
        )?;
        store.run(
            &format!(
                "UPDATE session_tasks SET state = '{WORKING}', ended_on = NULL \
                 WHERE task_id = ?1 AND session = ?2 AND state = '{ENDED}'"
            ),
            &taken,
        )?;
    } else if let Some(session) = &mark.released {
        store.run(
            &format!(
                "UPDATE session_tasks SET state = '{ENDED}', \
                 ended_on = coalesce(ended_on, {end}) \
                 WHERE task_id = ?1 AND state <> '{ENDED}' AND (session = ?2 OR (harness_ids IS NOT NULL \
                 AND EXISTS (SELECT 1 FROM json_each(harness_ids) WHERE value = ?2)))",
                end = end_sql(NOW)
            ),
            &[task, text(session)],
        )?;
    } else {
        store.run(
            &format!("UPDATE session_tasks SET state = '{ENDED}' WHERE task_id = ?1 AND state = '{STOPPED}'"),
            &[task],
        )?;
    }
    Ok(())
}

/// `add`, once for each `id`: answers whether the write counted, false for one whose `id` the store holds, which adds
/// nothing. The caller's connection is inside a transaction, so the id is kept only with what it added.
///
/// # Errors
/// When the caller's store cannot run a statement.
pub fn spend<S: Store>(store: &S, spend: &Spend) -> Result<bool, S::Error> {
    let fresh = store.run(
        "INSERT INTO spend_writes (id, at) \
         VALUES (?1, strftime('%Y-%m-%d %H:%M:%f', 'now') || '000') ON CONFLICT DO NOTHING",
        &[text(&spend.id)],
    )?;
    if fresh == 0 {
        return Ok(false);
    }
    store.run(
        "DELETE FROM spend_writes WHERE at < strftime('%Y-%m-%d %H:%M:%f', 'now', '-1 day') || '000'",
        &[],
    )?;
    add(store, spend)?;
    Ok(true)
}

/// Add each step to the event its task was at at its time, under its model and effort; one before the task's first Stay
/// is at no event and is dropped. One statement inserts every row, so a
/// connection that commits each statement holds the write lock only inside it and keeps all of the rows or none.
///
/// # Errors
/// When the caller's store cannot run a statement.
pub fn add<S: Store>(store: &S, spend: &Spend) -> Result<(), S::Error> {
    let mut rows = Vec::new();
    for step in &spend.steps {
        let at = Value::Text(stored(store, step.at)?);
        let task = Value::Text(uuid_of(store, &step.task)?);
        let event = store.text(
            "SELECT id FROM machine_events WHERE task_id = ?1 AND state_id IS NOT NULL AND occurred_on <= ?2 \
             ORDER BY occurred_on DESC, seq DESC LIMIT 1",
            &[task, at],
        )?;
        rows.extend(event.map(|machine_event_id| Row {
            id: Uuid::now_v7().to_string(),
            machine_event_id,
            step,
        }));
    }
    if !rows.is_empty() {
        // `WHERE true` keeps SQLite from reading `ON CONFLICT` as a join's.
        store.run(
            "INSERT INTO task_spend (id, machine_event_id, model, effort, steps, background, input, output, \
             cache_read, cache_write, compactions, wte, opening_steps, opening_input, opening_output, \
             opening_cache_read, opening_cache_write, opening_wte, building_steps, building_input, \
             building_output, building_cache_read, building_cache_write, building_wte) \
             SELECT value ->> 'id', value ->> 'machine_event_id', value ->> 'model', value ->> 'effort', \
             value ->> 'steps', value ->> 'background', value ->> 'input', value ->> 'output', \
             value ->> 'cache_read', value ->> 'cache_write', value ->> 'compactions', value ->> 'wte', \
             value ->> 'opening_steps', value ->> 'opening_input', value ->> 'opening_output', \
             value ->> 'opening_cache_read', value ->> 'opening_cache_write', value ->> 'opening_wte', \
             value ->> 'building_steps', value ->> 'building_input', value ->> 'building_output', \
             value ->> 'building_cache_read', value ->> 'building_cache_write', value ->> 'building_wte' \
             FROM json_each(?1) WHERE true \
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
             opening_wte = opening_wte + excluded.opening_wte, \
             building_steps = building_steps + excluded.building_steps, \
             building_input = building_input + excluded.building_input, \
             building_output = building_output + excluded.building_output, \
             building_cache_read = building_cache_read + excluded.building_cache_read, \
             building_cache_write = building_cache_write + excluded.building_cache_write, \
             building_wte = building_wte + excluded.building_wte",
            &[Value::Text(to_text(&rows))],
        )?;
    }
    Ok(())
}
