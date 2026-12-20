//! A machine event's history rows and a task's lane moves: the twin of `HistoryStore.write_machine` and `record_lane`
//! (`history/adapters/outbound/history.py`).

use rusqlite::{Connection, OptionalExtension, Transaction, params};
use serde_json::{Map, Value, json};
use uuid::Uuid;

use crate::events::{NAMED, declare_state, held, machine_id, queue, seconds};
use crate::machines::Machines;
use crate::runs;
use crate::writes::Stop;

/// The stream of one entry for each event that moved a machine.
const MOVES_STREAM: &str = "machine:moves";
/// The stream of one entry for each lane change of a task.
const LANES_STREAM: &str = "board:lanes";
/// The machine whose events are a task's lane moves.
const BOARD: &str = "board";
/// An event timed before this is a fixture's, not a run: 2023-01-01.
const EARLIEST_TIME: f64 = 1_672_531_200.0;
/// The machines that keep no history: their caller reads where they stand, and names the edge taken.
const STATE_ONLY: [&str; 2] = ["harness", "pr-checks"];
/// The run-keyed machines whose events are all kept; any other event with no task keeps only its latest state.
const RUN_TRAIL: [&str; 2] = ["alert-investigation", "dependency-update-review"];

/// The next history row's place among them.
const NEXT: &str = "(SELECT coalesce(max(seq), 0) + 1 FROM machine_events)";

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

/// Keep the history of event `event_id` with `fields`. `edge` is the `(from, to)` a state-only machine's event took.
pub(crate) fn record(
    transaction: &Transaction,
    machines: &mut Machines,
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
    };
    // an event of a task no row holds names it as a run, not as a task
    if let Some(task) = row.task
        && !held(transaction, task)?
    {
        row.run = row.run.or(Some(task));
        row.task = None;
    }
    if row.at < EARLIEST_TIME {
        eprintln!(
            "starpulse-writer: machine event {} timed {} is before {EARLIEST_TIME}, not recorded",
            row.event_id, row.at
        );
        return Ok(());
    }
    if STATE_ONLY.contains(&row.machine) {
        if let Some((from, to)) = edge {
            moved(transaction, &row, from, to)?;
        }
        return Ok(());
    }
    keep(transaction, machines, &row)
}

/// Put the edge the event took on the moves stream.
fn moved(transaction: &Transaction, row: &Row, from: &str, to: &str) -> rusqlite::Result<()> {
    let mut entry = json!({"machine": row.machine, "event": row.event, "from": from, "to": to});
    if let Some(task) = row.task {
        entry["task"] = json!(task);
    }
    if let Some(run) = row.run {
        entry["run"] = json!(run);
    }
    if row.depth != 0 {
        entry["depth"] = json!(row.depth);
    }
    queue(
        transaction,
        MOVES_STREAM,
        &format!("move:{}", row.event_id),
        &entry,
    )?;
    Ok(())
}

/// The newest row a task or run holds on a machine, the later of its newest by task and by run: its state's key.
fn newest(
    db: &Connection,
    key: &str,
    machine: &str,
) -> rusqlite::Result<Option<(Option<String>,)>> {
    let one = |column: &str, value: &str| {
        format!(
            "SELECT * FROM (SELECT occurred_on, seq, state_id FROM machine_events WHERE {column} = {value} \
             AND machine_id = (SELECT id FROM machines WHERE name = ?2) ORDER BY occurred_on DESC, seq DESC LIMIT 1)"
        )
    };
    db.prepare_cached(&format!(
        "SELECT s.key FROM ({} UNION ALL {}) e LEFT JOIN machine_states s ON s.id = e.state_id \
         ORDER BY e.occurred_on DESC, e.seq DESC LIMIT 1",
        one("task_id", NAMED),
        one("run", "?1"),
    ))?
    .query_row([key, machine], |row| Ok((row.get(0)?,)))
    .optional()
}

/// Each `(event, stored state)` of a task or run on a machine, oldest first.
fn steps(
    db: &Connection,
    key: &str,
    machine: &str,
) -> rusqlite::Result<Vec<(String, Option<String>)>> {
    db.prepare_cached(&format!(
        "SELECT e.event, s.key FROM machine_events e LEFT JOIN machine_states s ON s.id = e.state_id \
         WHERE (e.task_id = {NAMED} OR e.run = ?1) AND e.machine_id = (SELECT id FROM machines WHERE name = ?2) \
         ORDER BY e.occurred_on, e.seq"
    ))?
    .query_map([key, machine], |row| Ok((row.get(0)?, row.get(1)?)))?
    .collect()
}

/// Insert the event's history row, with the state it leaves its task or run in on a drawn machine.
fn keep(transaction: &Transaction, machines: &mut Machines, row: &Row) -> Result<(), Stop> {
    let drawn = machines.history(transaction, row.machine)?;
    let mut state = None;
    let mut before = None;
    if let (Some(drawn), Some(key)) = (&drawn, row.task.or(row.run)) {
        let after = |from: Option<&str>, event: &str| -> String {
            drawn
                .target(from, event)
                .or(from)
                .unwrap_or(drawn.initial())
                .to_owned()
        };
        before = match newest(transaction, key, row.machine)? {
            None => None,
            Some((Some(stored),)) => Some(stored),
            // a row recorded before states were kept: place the path from its start
            Some((None,)) => {
                let path = steps(transaction, key, row.machine)?;
                Some(
                    path.into_iter()
                        .fold(drawn.initial().to_owned(), |from, (event, stored)| {
                            stored.unwrap_or_else(|| after(Some(&from), &event))
                        }),
                )
            }
        };
        state = Some(after(before.as_deref(), row.event));
    }
    let machine = machine_id(transaction, row.machine)?;
    let state_id = match &state {
        None => None,
        Some(key) => {
            declare_state(transaction, &machine, key)?;
            Some(
                transaction
                    .prepare_cached(
                        "SELECT id FROM machine_states WHERE machine_id = ?1 AND key = ?2",
                    )?
                    .query_row([&machine, key], |found| found.get::<_, String>(0))?,
            )
        }
    };
    let task = row.task.map_or("NULL", |_| NAMED);
    let written = transaction
        .prepare_cached(&format!(
            "INSERT INTO machine_events (id, event_id, run, machine_id, event, actor, occurred_on, sha, state_id, \
             machine_version_id, task_id, seq) VALUES (?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, \
             (SELECT machine_version_id FROM machine_active WHERE machine_id = ?5), {task}, {NEXT}) ON CONFLICT DO NOTHING"
        ))?
        .execute(params![
            row.task,
            Uuid::now_v7().to_string(),
            row.event_id,
            row.run,
            machine,
            row.event,
            row.actor,
            runs::stored(transaction, row.at)?,
            row.sha,
            state_id,
        ])?;
    if written == 0 {
        return Ok(());
    }
    if let Some(drawn) = &drawn {
        let source = before.as_deref().unwrap_or(drawn.initial());
        if let Some(target) = drawn.target(Some(source), row.event) {
            moved(transaction, row, source, target)?;
        }
    }
    if let (None, Some(run)) = (row.task, row.run)
        && !RUN_TRAIL.contains(&row.machine)
    {
        transaction
            .prepare_cached(
                "DELETE FROM machine_events WHERE task_id IS NULL AND run = ?1 AND machine_id = ?2 AND seq < \
                 (SELECT max(seq) FROM machine_events WHERE run = ?1 AND machine_id = ?2)",
            )?
            .execute([run, &machine])?;
    }
    Ok(())
}

/// Keep `task`'s move into lane `status` at `at`, and the lane `entry` a written move logs; false for a move that
/// repeats its source's last lane or one the history holds, and for a lane or a task no row holds.
pub(crate) fn lane(
    transaction: &Transaction,
    event_id: &str,
    task: &str,
    status: &str,
    at: f64,
    actor: Option<&str>,
    entry: Option<&Map<String, Value>>,
) -> Result<bool, Stop> {
    // a source's change (`<source>/<id>`) is compared with that source's own
    let source = event_id
        .split_once('/')
        .filter(|(name, _)| !name.is_empty())
        .map(|(name, _)| format!("{name}/"));
    let sent = "(?3 IS NULL OR substr(event_id, 1, length(?3)) = ?3)";
    let board = "(SELECT id FROM machines WHERE name = ?2)";
    let last: Option<(Option<String>,)> = transaction
        .prepare_cached(&format!(
            "SELECT s.key FROM machine_events e LEFT JOIN machine_states s ON s.id = e.state_id \
             WHERE e.machine_id = {board} AND e.task_id = {NAMED} AND {sent} \
             ORDER BY e.occurred_on DESC, e.seq DESC LIMIT 1"
        ))?
        .query_row(params![task, BOARD, source], |row| Ok((row.get(0)?,)))
        .optional()?;
    if last.and_then(|(state,)| state).as_deref() == Some(status) {
        return Ok(false);
    }
    let machine = machine_id(transaction, BOARD)?;
    let state: Option<String> = transaction
        .prepare_cached("SELECT id FROM machine_states WHERE machine_id = ?1 AND key = ?2")?
        .query_row([machine.as_str(), status], |row| row.get(0))
        .optional()?;
    let Some(state) = state else {
        eprintln!(
            "starpulse-writer: lane {status} of {event_id} is no state of the board machine, not recorded"
        );
        return Ok(false);
    };
    let occurred = runs::stored(transaction, at)?;
    let written = transaction
        .prepare_cached(&format!(
            "INSERT INTO machine_events (id, event_id, machine_id, event, actor, occurred_on, state_id, \
             machine_version_id, task_id, seq) SELECT ?4, ?5, ?6, ?7, ?8, ?9, ?10, \
             (SELECT machine_version_id FROM machine_active WHERE machine_id = ?6), {NAMED}, {NEXT} \
             WHERE EXISTS (SELECT 1 FROM tasks WHERE id = {NAMED}) AND NOT EXISTS (\
             SELECT 1 FROM machine_events WHERE machine_id = {board} AND task_id = {NAMED} AND state_id = ?10 \
             AND occurred_on = ?9 AND {sent}) ON CONFLICT DO NOTHING"
        ))?
        .execute(params![
            task,
            BOARD,
            source,
            Uuid::now_v7().to_string(),
            event_id,
            machine,
            format!("to_{status}"),
            actor,
            occurred,
            state,
        ])?;
    if written == 1
        && let Some(entry) = entry
    {
        queue(transaction, LANES_STREAM, event_id, entry)?;
    }
    Ok(written == 1)
}
