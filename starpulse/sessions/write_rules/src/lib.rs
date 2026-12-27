//! The task a session is bound to and what its Model requests spent. The writer and Python (`sessions/extension`) both
//! write them through here: the caller's `Store` runs each statement on its own connection, so this crate opens no store.
//! The writer keeps each spend write's id for a day, so one sent to it again adds nothing a second time.

pub use rusqlite::types::Value;
use rusqlite::{OptionalExtension, Transaction, params_from_iter};
use serde::{Deserialize, Serialize};
use starpulse_engine::{Stop, time, to_text};
use uuid::Uuid;

/// The caller's connection: inside its transaction, or one that commits each statement.
pub trait Store {
    type Error: From<Stop>;

    /// Run `sql` with `params` bound to `?1` onwards: the rows it changed.
    ///
    /// # Errors
    /// When the connection cannot run it.
    fn run(&self, sql: &str, params: &[Value]) -> Result<usize, Self::Error>;

    /// The first column of the first row `sql` reads, None for no row or a null.
    ///
    /// # Errors
    /// When the connection cannot read it.
    fn text(&self, sql: &str, params: &[Value]) -> Result<Option<String>, Self::Error>;
}

impl Store for Transaction<'_> {
    type Error = Stop;

    fn run(&self, sql: &str, params: &[Value]) -> Result<usize, Stop> {
        Ok(self
            .prepare_cached(sql)?
            .execute(params_from_iter(params))?)
    }

    fn text(&self, sql: &str, params: &[Value]) -> Result<Option<String>, Stop> {
        let mut statement = self.prepare_cached(sql)?;
        let found = statement.query_row(params_from_iter(params), |row| row.get(0));
        Ok(found.optional()?.flatten())
    }
}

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
}

/// The model and effort that did most of a session's main-thread work.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Ran {
    harness: String,
    session: String,
    model: String,
    effort: Option<String>,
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
    // The part that was the main session's steps outside a review round; a sender without them had none.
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
    ran: Option<Ran>,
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

/// The UUID the task `key` names, the key itself for one no row holds.
fn uuid_of<S: Store>(store: &S, key: &str) -> Result<String, S::Error> {
    let found = store.text("SELECT id FROM tasks WHERE key = ?1", &[text(key)])?;
    Ok(found.unwrap_or_else(|| key.to_owned()))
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
    let held = store.text(
        "SELECT task_id FROM session_tasks WHERE harness = ?1 AND session = ?2",
        &[harness.clone(), session.clone()],
    )?;
    if held.is_some_and(|held| binding.dispatch.is_none() || held != task) {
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
                "SELECT id FROM session_tasks WHERE task_id = ?1 AND state <> 'ended' \
                 AND NOT (harness = ?2 AND session = ?3) \
                 AND (coalesce(dispatched_on, at, '') > ?4 OR NOT (?5 OR session IS ?6))",
                &moving,
            )?
        }
        None => store.text(
            "SELECT id FROM session_tasks WHERE task_id = ?1 AND state <> 'ended' \
             AND NOT (harness = ?2 AND session = ?3)",
            &others,
        )?,
    };
    let (state, ended) = if outranked.is_some() {
        ("ended", since)
    } else {
        store.run(
            "UPDATE session_tasks SET state = 'ended', ended_on = ?4 \
             WHERE task_id = ?1 AND state <> 'ended' AND NOT (harness = ?2 AND session = ?3)",
            &[&others[..], &[since]].concat(),
        )?;
        ("working", Value::Null)
    };
    store.run(
        "INSERT INTO session_tasks \
         (id, harness, session, task_id, at, reason, state, ended_on, dispatch_name, replaces, rebind, dispatched_on, \
         account) VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?11, ?12, ?13) \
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
            binding.reason.clone().into(),
            text(state),
            ended,
            dispatch.and_then(|dispatch| dispatch.name.clone()).into(),
            dispatch
                .and_then(|dispatch| dispatch.replaces.clone())
                .into(),
            dispatch.map(|dispatch| dispatch.rebind).into(),
            dispatched.into(),
            binding.account.clone().into(),
        ],
    )?;
    Ok(())
}

/// The SQL of the session holding the task of the `tasks` row `t`: its live session row's, empty with none.
pub const HOLDER: &str = "coalesce((SELECT h.session FROM session_tasks h \
     WHERE h.task_id = t.id AND h.state <> 'ended'), '')";

/// The session the task of `t`, the tasks table, records as its holder: the one whose row its last claim marked, "" with
/// none. A dispatch's row is live before its claim.
pub const CLAIMED: &str = "coalesce((SELECT c.session FROM session_tasks c \
     WHERE c.task_id = t.id AND c.claimed_on IS NOT NULL), '')";

/// The key of another task whose row names `session`, when no row of the task `uuid` does.
fn held_elsewhere<S: Store>(
    store: &S,
    uuid: &str,
    session: &str,
) -> Result<Option<String>, S::Error> {
    store.text(
        "SELECT coalesce((SELECT key FROM tasks WHERE id = s.task_id), s.task_id) FROM session_tasks s \
         WHERE (s.session = ?2 OR (s.harness_ids IS NOT NULL AND EXISTS (SELECT 1 FROM json_each(s.harness_ids) \
         WHERE value = ?2))) AND NOT EXISTS (SELECT 1 FROM session_tasks o WHERE o.task_id = ?1 AND (o.session = ?2 \
         OR (o.harness_ids IS NOT NULL AND EXISTS (SELECT 1 FROM json_each(o.harness_ids) WHERE value = ?2))))",
        &[text(uuid), text(session)],
    )
}

/// Record the claim of `task` (its key or UUID) by `session` on the session rows, or with "" its release: the
/// session's row becomes the task's one live row, one made for a session that has none. A session another task's row
/// names takes no second task: that task's key is answered and nothing is written.
///
/// # Errors
/// When the caller's store cannot run a statement.
pub fn hold<S: Store>(store: &S, task: &str, session: &str) -> Result<Option<String>, S::Error> {
    let id = uuid_of(store, task)?;
    let uuid = Value::Text(id.clone());
    if session.is_empty() {
        // the claimed row ends with its claim; a dispatch's row not yet claimed stands
        store.run(
            "UPDATE session_tasks SET state = 'ended', \
             ended_on = coalesce(ended_on, strftime('%Y-%m-%d %H:%M:%f', 'now') || '000') \
             WHERE task_id = ?1 AND claimed_on IS NOT NULL AND state <> 'ended'",
            std::slice::from_ref(&uuid),
        )?;
        store.run(
            "UPDATE session_tasks SET claimed_on = NULL WHERE task_id = ?1 AND claimed_on IS NOT NULL",
            &[uuid],
        )?;
        return Ok(None);
    }
    if let Some(other) = held_elsewhere(store, &id, session)? {
        return Ok(Some(other));
    }
    let own = store.text(
        "SELECT id FROM session_tasks WHERE task_id = ?1 AND (session = ?2 OR (harness_ids IS NOT NULL \
         AND EXISTS (SELECT 1 FROM json_each(harness_ids) WHERE value = ?2))) ORDER BY session = ?2 DESC LIMIT 1",
        &[uuid.clone(), text(session)],
    )?;
    // the others end and lose their claim first: a task has at most one live row and one claimed row
    store.run(
        "UPDATE session_tasks SET claimed_on = NULL WHERE task_id = ?1 AND claimed_on IS NOT NULL AND id IS NOT ?2",
        &[uuid.clone(), own.clone().into()],
    )?;
    store.run(
        "UPDATE session_tasks SET state = 'ended', \
         ended_on = coalesce(ended_on, strftime('%Y-%m-%d %H:%M:%f', 'now') || '000') \
         WHERE task_id = ?1 AND state <> 'ended' AND id IS NOT ?2",
        &[uuid.clone(), own.clone().into()],
    )?;
    if let Some(row) = own {
        store.run(
            "UPDATE session_tasks SET state = 'working', ended_on = NULL WHERE id = ?1 AND state = 'ended'",
            &[Value::Text(row.clone())],
        )?;
        store.run(
            "UPDATE session_tasks SET claimed_on = coalesce(claimed_on, strftime('%Y-%m-%d %H:%M:%f', 'now') || '000') \
             WHERE id = ?1",
            &[Value::Text(row)],
        )?;
    } else {
        store.run(
            "INSERT INTO session_tasks (id, harness, session, task_id, at, state, claimed_on) \
             VALUES (?1, 'claude-code', ?2, ?3, strftime('%Y-%m-%d %H:%M:%f', 'now') || '000', 'working', \
             strftime('%Y-%m-%d %H:%M:%f', 'now') || '000')",
            &[Value::Text(Uuid::now_v7().to_string()), text(session), uuid],
        )?;
    }
    Ok(None)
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
            "UPDATE session_tasks SET nudged_on = ?2 WHERE task_id = ?1 AND state <> 'ended'",
            &[task, Value::Text(stored(store, at)?)],
        )?;
    } else if let Some(session) = &mark.taken {
        let taken = [task, text(session)];
        // the others end first: a task has at most one live row. A session with no row leaves them as they are
        store.run(
            "UPDATE session_tasks SET state = 'ended', ended_on = strftime('%Y-%m-%d %H:%M:%f', 'now') || '000' \
             WHERE task_id = ?1 AND state <> 'ended' AND session <> ?2 \
             AND EXISTS (SELECT 1 FROM session_tasks WHERE task_id = ?1 AND session = ?2)",
            &taken,
        )?;
        store.run(
            "UPDATE session_tasks SET state = 'working', ended_on = NULL \
             WHERE task_id = ?1 AND session = ?2 AND state = 'ended'",
            &taken,
        )?;
    } else if let Some(session) = &mark.released {
        store.run(
            "UPDATE session_tasks SET state = 'ended', \
             ended_on = coalesce(ended_on, strftime('%Y-%m-%d %H:%M:%f', 'now') || '000') \
             WHERE task_id = ?1 AND state <> 'ended' AND (session = ?2 OR (harness_ids IS NOT NULL \
             AND EXISTS (SELECT 1 FROM json_each(harness_ids) WHERE value = ?2)))",
            &[task, text(session)],
        )?;
    } else {
        store.run(
            "UPDATE session_tasks SET state = 'ended' WHERE task_id = ?1 AND state = 'stopped'",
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
/// is at no event and is dropped. `ran` is kept on its session's binding. One statement inserts every row, so a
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
    if let Some(ran) = &spend.ran {
        store.run(
            "UPDATE session_tasks SET model = ?3, effort = ?4 WHERE harness = ?1 AND (session = ?2 OR \
             (harness_ids IS NOT NULL AND EXISTS (SELECT 1 FROM json_each(harness_ids) WHERE value = ?2)))",
            &[
                text(&ran.harness),
                text(&ran.session),
                text(&ran.model),
                ran.effort.clone().into(),
            ],
        )?;
    }
    Ok(())
}
