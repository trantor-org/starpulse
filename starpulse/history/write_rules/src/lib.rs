//! A machine event's history rows and a task's lane moves. The writer and Python (`history/verdicts`) both write them
//! through here: the caller's `Store` runs each statement on its own connection, so this crate opens no store.

use std::rc::Rc;

use serde_json::{Map, Value, json};
use starpulse_contracts::{RUN_TRAIL, STATE_ONLY};
use starpulse_engine::{NAMED, Stop, seconds, time};
use uuid::Uuid;

/// The stream of one entry for each event that moved a machine.
const MOVES_STREAM: &str = "machine:moves";
/// The stream of one entry for each lane change of a task.
const LANES_STREAM: &str = "board:lanes";
/// The machine whose events are a task's lane moves.
const BOARD: &str = "board";
/// An event timed before this is a fixture's, not a run: 2023-01-01.
const EARLIEST_TIME: f64 = 1_672_531_200.0;

/// The next history row's place among them.
const NEXT: &str = "(SELECT coalesce(max(seq), 0) + 1 FROM machine_events)";

/// A row a statement read: each column as text, or null.
pub type Read = Vec<Option<String>>;

/// A machine as history draws it.
pub trait Drawn {
    /// The state a new subject stands in.
    fn initial(&self) -> &str;
    /// Where `event` leaves a subject now at `current`, or None when the machine declares it from there nowhere
    /// definite.
    ///
    /// # Errors
    /// When the caller's machine cannot answer.
    fn target(&self, current: Option<&str>, event: &str) -> Result<Option<String>, Stop>;
}

/// The caller's connection, inside its transaction, and what it alone knows of the store.
pub trait Store {
    /// The rows `sql` reads with `params` bound to `?1` onwards; every column it selects is text.
    fn rows(&self, sql: &str, params: &[Option<&str>]) -> Result<Vec<Read>, Stop>;
    /// Run `sql` with `params`: the rows it changed.
    fn execute(&self, sql: &str, params: &[Option<&str>]) -> Result<usize, Stop>;
    /// The id of the machine `name`, a row made for one that has none.
    fn machine_id(&self, name: &str) -> Result<String, Stop>;
    /// Give `machine` a row for `state`: one it is drawn with may have none yet.
    fn declare(&self, machine: &str, state: &str) -> Result<(), Stop>;
    /// Queue event `event_id` of `stream` on the outbox.
    fn queue(&self, stream: &str, event_id: &str, fields: &Value) -> Result<(), Stop>;
    /// The machine `name` as history draws it, None for one it does not draw.
    fn drawn(&mut self, name: &str) -> Result<Option<Rc<dyn Drawn>>, Stop>;
    /// Say why a write kept nothing.
    fn warn(&self, message: &str);
}

/// A `machine:events` entry as its history row names it, keyed by a task a row holds, else by a run.
struct Row<'a> {
    event_id: &'a str,
    machine: &'a str,
    event: &'a str,
    task: Option<&'a str>,
    run: Option<&'a str>,
    actor: Option<&'a str>,
    at: f64,
    sha: Option<&'a str>,
    /// How many policy actions led to the event.
    depth: i64,
    /// The fields the event was stored with.
    data: Option<&'a Value>,
}

fn text<'a>(fields: &'a Map<String, Value>, name: &str) -> Option<&'a str> {
    fields
        .get(name)
        .and_then(Value::as_str)
        .filter(|text| !text.is_empty())
}

fn required<'a>(fields: &'a Map<String, Value>, name: &str) -> Result<&'a str, Stop> {
    fields
        .get(name)
        .and_then(Value::as_str)
        .ok_or_else(|| Stop::Malformed(format!("an entry names no {name}")))
}

/// Whether a Task row holds the UUID `key` names.
fn held(store: &impl Store, key: &str) -> Result<bool, Stop> {
    let sql = format!("SELECT id FROM tasks WHERE id = {NAMED}");
    Ok(!store.rows(&sql, &[Some(key)])?.is_empty())
}

/// Column `index` of the first row read, None for no row or a null.
fn first(rows: Vec<Read>, index: usize) -> Option<String> {
    rows.into_iter()
        .next()
        .and_then(|row| row.into_iter().nth(index).flatten())
}

/// `at` as a time column holds it.
fn stored(store: &impl Store, at: f64) -> Result<String, Stop> {
    time::stored_with(at, |seconds| {
        let rows = store.rows(
            "SELECT strftime('%Y-%m-%d %H:%M:%S', ?1, 'unixepoch')",
            &[Some(&seconds.to_string())],
        )?;
        Ok(first(rows, 0))
    })
}

/// Keep the history of event `event_id` with `fields`. `edge` is the `(from, to)` a state-only machine's event took.
///
/// # Errors
/// When `fields` names no machine, event or time, or the store refuses a statement.
pub fn record(
    store: &mut impl Store,
    event_id: &str,
    fields: &Map<String, Value>,
    edge: Option<&(String, String)>,
) -> Result<(), Stop> {
    let at = fields.get("time").and_then(seconds);
    let data = fields.get("data").and_then(Value::as_object);
    let mut row = Row {
        event_id: text(fields, "event_id").unwrap_or(event_id),
        machine: required(fields, "machine")?,
        event: required(fields, "event")?,
        task: text(fields, "task"),
        run: text(fields, "run"),
        actor: fields.get("actor").and_then(Value::as_str),
        at: at.ok_or_else(|| Stop::Malformed("an entry names no time".to_owned()))?,
        sha: data
            .and_then(|data| data.get("sha"))
            .and_then(Value::as_str),
        depth: data
            .and_then(|data| data.get("depth"))
            .and_then(Value::as_i64)
            .unwrap_or(0),
        data: fields.get("data"),
    };
    // an event of a task no row holds names it as a run, not as a task
    if let Some(task) = row.task
        && !held(store, task)?
    {
        row.run = row.run.or(Some(task));
        row.task = None;
    }
    if row.at < EARLIEST_TIME {
        store.warn(&format!(
            "machine event {} timed {} is before {EARLIEST_TIME}, not recorded",
            row.event_id, row.at
        ));
        return Ok(());
    }
    if STATE_ONLY.contains(&row.machine) {
        if let Some((from, to)) = edge {
            moved(store, &row, from, to)?;
        }
        return Ok(());
    }
    keep(store, &row)
}

/// Put the edge the event took on the moves stream, with the event's `data` and `actor` for a rule to test.
fn moved(store: &impl Store, row: &Row, from: &str, to: &str) -> Result<(), Stop> {
    let mut entry = json!({"machine": row.machine, "event": row.event, "from": from, "to": to});
    if let Some(data) = row.data {
        entry["data"] = data.clone();
    }
    if let Some(actor) = row.actor {
        entry["actor"] = json!(actor);
    }
    if let Some(task) = row.task {
        entry["task"] = json!(task);
    }
    if let Some(run) = row.run {
        entry["run"] = json!(run);
    }
    if row.depth != 0 {
        entry["depth"] = json!(row.depth);
    }
    store.queue(MOVES_STREAM, &format!("move:{}", row.event_id), &entry)
}

/// The last row recorded of a task or run on a machine, by task or by run: its stored state. An event may arrive after
/// one timed later, and the `machine_tasks` row takes events as they arrive, so arrival (`seq`) orders them, not time.
fn last_recorded(store: &impl Store, key: &str, machine: &str) -> Result<Option<Read>, Stop> {
    let one = |column: &str, value: &str| {
        format!(
            "SELECT * FROM (SELECT seq, state_id FROM machine_events WHERE {column} = {value} \
             AND machine_id = (SELECT id FROM machines WHERE name = ?2) ORDER BY seq DESC LIMIT 1)"
        )
    };
    let sql = format!(
        "SELECT s.key FROM ({} UNION ALL {}) e LEFT JOIN machine_states s ON s.id = e.state_id \
         ORDER BY e.seq DESC LIMIT 1",
        one("task_id", NAMED),
        one("run", "?1"),
    );
    let rows = store.rows(&sql, &[Some(key), Some(machine)])?;
    Ok(rows.into_iter().next())
}

/// Each `(event, stored state)` of a task or run on a machine, first recorded first.
fn steps(store: &impl Store, key: &str, machine: &str) -> Result<Vec<Read>, Stop> {
    store.rows(
        &format!(
            "SELECT e.event, s.key FROM machine_events e LEFT JOIN machine_states s ON s.id = e.state_id \
             WHERE (e.task_id = {NAMED} OR e.run = ?1) AND e.machine_id = (SELECT id FROM machines WHERE name = ?2) \
             ORDER BY e.seq"
        ),
        &[Some(key), Some(machine)],
    )
}

/// The state the last recorded row of `key` leaves it in; a row recorded before states were kept is placed by its path.
fn before(
    store: &impl Store,
    drawn: &dyn Drawn,
    key: &str,
    machine: &str,
) -> Result<Option<String>, Stop> {
    let Some(last) = last_recorded(store, key, machine)? else {
        return Ok(None);
    };
    if let Some(stored) = last.into_iter().next().flatten() {
        return Ok(Some(stored));
    }
    steps(store, key, machine)?
        .into_iter()
        .try_fold(drawn.initial().to_owned(), |from, step| {
            let mut columns = step.into_iter();
            let event = columns.next().flatten().unwrap_or_default();
            match columns.next().flatten() {
                Some(stored) => Ok(stored),
                None => after(drawn, Some(&from), &event),
            }
        })
        .map(Some)
}

/// Where `event` leaves a subject that stood in `from`: where `drawn` places it, else where it stood.
fn after(drawn: &dyn Drawn, from: Option<&str>, event: &str) -> Result<String, Stop> {
    Ok(drawn
        .target(from, event)?
        .unwrap_or_else(|| from.unwrap_or(drawn.initial()).to_owned()))
}

/// Insert the event's history row, with the state it leaves its task or run in on a drawn machine.
fn keep(store: &mut impl Store, row: &Row) -> Result<(), Stop> {
    let drawn = store.drawn(row.machine)?;
    let store = &*store;
    let mut state = None;
    let mut left = None;
    if let (Some(drawn), Some(key)) = (&drawn, row.task.or(row.run)) {
        left = before(store, drawn.as_ref(), key, row.machine)?;
        state = Some(after(drawn.as_ref(), left.as_deref(), row.event)?);
    }
    let machine = store.machine_id(row.machine)?;
    let state_id = match &state {
        None => None,
        Some(key) => {
            store.declare(row.machine, key)?;
            state_id(store, &machine, key)?
        }
    };
    let task = row.task.map_or("NULL", |_| NAMED);
    let written = store.execute(
        &format!(
            "INSERT INTO machine_events (id, event_id, run, machine_id, event, actor, occurred_on, sha, state_id, \
             machine_version_id, task_id, seq) VALUES (?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, \
             (SELECT machine_version_id FROM machine_active WHERE machine_id = ?5), {task}, {NEXT}) ON CONFLICT DO NOTHING"
        ),
        &[
            row.task,
            Some(&Uuid::now_v7().to_string()),
            Some(row.event_id),
            row.run,
            Some(&machine),
            Some(row.event),
            row.actor,
            Some(&stored(store, row.at)?),
            row.sha,
            state_id.as_deref(),
        ],
    )?;
    if written == 0 {
        return Ok(());
    }
    if let Some(drawn) = &drawn {
        let source = left.as_deref().unwrap_or(drawn.initial());
        if let Some(target) = drawn.target(Some(source), row.event)? {
            moved(store, row, source, &target)?;
        }
    }
    if let (None, Some(run)) = (row.task, row.run)
        && !RUN_TRAIL.contains(&row.machine)
    {
        store.execute(
            "DELETE FROM machine_events WHERE task_id IS NULL AND run = ?1 AND machine_id = ?2 AND seq < \
             (SELECT max(seq) FROM machine_events WHERE run = ?1 AND machine_id = ?2)",
            &[Some(run), Some(&machine)],
        )?;
    }
    Ok(())
}

/// The id of the state row of `key` on the machine of id `machine`, None when it has none.
fn state_id(store: &impl Store, machine: &str, key: &str) -> Result<Option<String>, Stop> {
    let rows = store.rows(
        "SELECT id FROM machine_states WHERE machine_id = ?1 AND key = ?2",
        &[Some(machine), Some(key)],
    )?;
    Ok(first(rows, 0))
}

/// The `<source>/` a source's change (`<source>/<id>`) is compared within; None for a board's own.
fn source(event_id: &str) -> Option<String> {
    event_id
        .split_once('/')
        .filter(|(name, _)| !name.is_empty())
        .map(|(name, _)| format!("{name}/"))
}

/// The lane rows sent by the source `?3` names, any for a null.
const SENT: &str = "(?3 IS NULL OR substr(event_id, 1, length(?3)) = ?3)";
const BOARD_ID: &str = "(SELECT id FROM machines WHERE name = ?2)";

/// Keep `task`'s move into lane `status` at `at`, and the lane `entry` a written move logs; false for a move that
/// repeats its source's last lane or one the history holds, and for a lane or a task no row holds.
///
/// # Errors
/// When the store refuses a statement or `at` is no time.
pub fn lane(
    store: &impl Store,
    event_id: &str,
    task: &str,
    status: &str,
    at: f64,
    actor: Option<&str>,
    entry: Option<&Map<String, Value>>,
) -> Result<bool, Stop> {
    let last = store.rows(
        &format!(
            "SELECT s.key FROM machine_events e LEFT JOIN machine_states s ON s.id = e.state_id \
             WHERE e.machine_id = {BOARD_ID} AND e.task_id = {NAMED} AND {SENT} \
             ORDER BY e.occurred_on DESC, e.seq DESC LIMIT 1"
        ),
        &[Some(task), Some(BOARD), source(event_id).as_deref()],
    )?;
    if first(last, 0).as_deref() == Some(status) {
        return Ok(false);
    }
    let written = add_lane(store, event_id, task, status, at, actor)?;
    if written && let Some(entry) = entry {
        store.queue(LANES_STREAM, event_id, &Value::Object(entry.clone()))?;
    }
    Ok(written)
}

/// Add the lane row of a move, whatever the task's last lane is, as an import of an earlier history does; false for
/// a move the history holds, and for a lane or a task no row holds.
///
/// # Errors
/// When the store refuses a statement or `at` is no time.
pub fn add_lane(
    store: &impl Store,
    event_id: &str,
    task: &str,
    status: &str,
    at: f64,
    actor: Option<&str>,
) -> Result<bool, Stop> {
    // one statement answers the ids and spells the time: a lane record's statement count is bounded
    let mut ids = None;
    let occurred = time::stored_with(at, |seconds| {
        let rows = store.rows(
            "SELECT strftime('%Y-%m-%d %H:%M:%S', ?3, 'unixepoch'), s.machine_id, s.id FROM (SELECT 1) \
             LEFT JOIN machine_states s ON s.key = ?1 AND s.machine_id = (SELECT id FROM machines WHERE name = ?2)",
            &[Some(status), Some(BOARD), Some(&seconds.to_string())],
        )?;
        let mut columns = rows.into_iter().next().unwrap_or_default().into_iter();
        let whole = columns.next().flatten();
        ids = columns.next().flatten().zip(columns.next().flatten());
        Ok::<_, Stop>(whole)
    })?;
    let Some((machine, state)) = ids else {
        store.warn(&format!(
            "lane {status} of {event_id} is no state of the board machine, not recorded"
        ));
        return Ok(false);
    };
    let written = store.execute(
        &format!(
            "INSERT INTO machine_events (id, event_id, machine_id, event, actor, occurred_on, state_id, \
             machine_version_id, task_id, seq) SELECT ?4, ?5, ?6, ?7, ?8, ?9, ?10, \
             (SELECT machine_version_id FROM machine_active WHERE machine_id = ?6), {NAMED}, {NEXT} \
             WHERE EXISTS (SELECT 1 FROM tasks WHERE id = {NAMED}) AND NOT EXISTS (\
             SELECT 1 FROM machine_events WHERE machine_id = {BOARD_ID} AND task_id = {NAMED} AND state_id = ?10 \
             AND occurred_on = ?9 AND {SENT}) ON CONFLICT DO NOTHING"
        ),
        &[
            Some(task),
            Some(BOARD),
            source(event_id).as_deref(),
            Some(&Uuid::now_v7().to_string()),
            Some(event_id),
            Some(&machine),
            Some(&format!("to_{status}")),
            actor,
            Some(&occurred),
            Some(&state),
        ],
    )?;
    Ok(written == 1)
}
