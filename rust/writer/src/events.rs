//! An appended event's outbox row, and a `machine:events` entry placed on its task's `machine_tasks` row and card: the
//! twin of `event_log/readmodel/machine_place.py`, `machine_fold.py` and `card_fields.restate_phase`.

use std::rc::Rc;

use rusqlite::{Connection, OptionalExtension, Transaction, params};
use serde::{Deserialize, Serialize};
use serde_json::{Map, Value, json};
use uuid::Uuid;

use crate::history;
use crate::machines::{Drawn, Machines};
use crate::runs;
use crate::writes::{Stop, from_text, to_text};

const STREAM: &str = "machine:events";
/// The machine whose rows live in the `latest` bucket, which the writer does not reach: its caller places it.
const BUCKET_KEPT: &str = "harness";
/// How many of a task's latest steps travel with it; a machine a third party moves keeps more.
const TRAIL: usize = 12;
const TRAIL_SOURCED: usize = 120;
/// The steps a reader needs past the cap, each event's newest.
const PINNED: [&str; 5] = [
    "SESSION_DISPATCHED",
    "SESSION_STARTED",
    "SESSION_ENDED",
    "DELIVER_STARTED",
    "DELIVER_FINISHED",
];

/// Queue event `event_id` of `stream`, unclaimed, for the drain to publish once committed; false when the outbox holds it
/// still, so it is not queued again.
pub(crate) fn queue<T: Serialize>(
    transaction: &Transaction,
    stream: &str,
    event_id: &str,
    fields: &T,
) -> rusqlite::Result<bool> {
    let queued = transaction
        .prepare_cached(
            "INSERT INTO event_outbox (id, seq, stream, event_id, fields, at) \
             VALUES (?1, (SELECT coalesce(max(seq), 0) + 1 FROM event_outbox), ?2, ?3, ?4, \
             strftime('%Y-%m-%d %H:%M:%f', 'now') || '000') ON CONFLICT DO NOTHING",
        )?
        .execute(params![
            Uuid::now_v7().to_string(),
            stream,
            event_id,
            to_text(fields)
        ])?;
    Ok(queued == 1)
}

/// Queue the event and, when it is new, keep its history and place it: `[cursor, new]`. A history or placement that
/// fails keeps none of its own rows and leaves the event queued, as the Python append does.
pub(crate) fn append(
    transaction: &Transaction,
    machines: &mut Machines,
    stream: &str,
    event_id: &str,
    fields: &Map<String, Value>,
    task_keys: Option<&str>,
    edge: Option<&(String, String)>,
) -> Result<Value, Stop> {
    let new = queue(transaction, stream, event_id, fields)?;
    if new && stream == STREAM {
        kept(transaction, "followed", event_id, |transaction| {
            history::record(transaction, machines, event_id, fields, edge)?;
            kept(transaction, "placed", event_id, |transaction| {
                place(transaction, machines, event_id, fields, task_keys)
            })
        })?;
    }
    let cursor: Option<i64> = transaction
        .prepare_cached("SELECT seq FROM event_outbox WHERE event_id = ?1")?
        .query_row([event_id], |row| row.get(0))
        .optional()?;
    Ok(json!([cursor, new]))
}

/// Make `write` in the savepoint `name`: one that stops keeps nothing and is logged. A store error while placing is
/// returned instead, so the history around it is dropped too, as is one for which `SQLite` ended the transaction.
fn kept(
    transaction: &Transaction,
    name: &str,
    event_id: &str,
    write: impl FnOnce(&Transaction) -> Result<(), Stop>,
) -> Result<(), Stop> {
    transaction.execute_batch(&format!("SAVEPOINT {name}"))?;
    if let Err(stop) = write(transaction) {
        let reason = match stop {
            // SQLite ended the whole transaction, the event with it
            Stop::Store(error) if transaction.is_autocommit() => return Err(error.into()),
            Stop::Store(error) if name == "placed" => return Err(error.into()),
            Stop::Store(error) => error.to_string(),
            Stop::Malformed(reason) => reason,
            Stop::Invalid(_) => "its rules refuse it".to_owned(),
        };
        eprintln!("starpulse-writer: {event_id} was appended and not {name}: {reason}");
        transaction.execute_batch(&format!("ROLLBACK TO {name}"))?;
    }
    transaction.execute_batch(&format!("RELEASE {name}"))?;
    Ok(())
}

/// A `machine:events` entry's fields, as `MachineEvent` reads them.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Entry {
    #[serde(default)]
    event_id: String,
    machine: String,
    event: String,
    task: Option<String>,
    run: Option<String>,
    time: Value,
    data: Option<Map<String, Value>>,
    #[serde(default, rename = "actor")]
    _actor: String,
    #[serde(default, rename = "source")]
    _source: String,
}

#[derive(Deserialize, Serialize)]
struct Step {
    state: String,
    event: String,
    at: f64,
    id: Option<String>,
    #[serde(skip)]
    data: Option<Value>,
}

/// A task's row of one machine.
#[derive(Default)]
struct Agent {
    state: Option<String>,
    steps: i64,
    trail: Vec<Step>,
}

fn place(
    transaction: &Transaction,
    machines: &mut Machines,
    event_id: &str,
    fields: &Map<String, Value>,
    task_keys: Option<&str>,
) -> Result<(), Stop> {
    let Ok(event) = Entry::deserialize(Value::Object(fields.clone())) else {
        return Ok(());
    };
    let at = seconds(&event.time);
    let (Some(at), Some(task), true) = (
        at,
        event.task.as_ref().or(event.run.as_ref()),
        event.task.is_some() != event.run.is_some(),
    ) else {
        return Ok(());
    };
    if event.machine == BUCKET_KEPT {
        return Ok(());
    }
    let Some(drawn) = machines.drawn(transaction, &event.machine)? else {
        return Ok(());
    };
    let marked = transaction
        .prepare_cached(
            "UPDATE event_outbox SET placed = 1 WHERE event_id = ?1 AND placed IS NOT 1",
        )?
        .execute([event_id])?;
    // the Board's tasks come from their own writes
    if marked == 0
        || event.machine == "board"
        || event.run.is_none() && !machines.is_key(task_keys, task)?
    {
        return Ok(());
    }
    let before = load(transaction, &event.machine, task)?;
    // an event the stream acked appends again when sent again; its step is placed already
    // a step that names its subject is matched by it alone, so two subjects may move at once
    let placed =
        before.trail.iter().any(
            |step| match step.id.as_deref().filter(|id| !id.is_empty()) {
                Some(id) => id == event.event_id,
                None => step.event == event.event && step.at.to_bits() == at.to_bits(),
            },
        );
    if placed {
        return Ok(());
    }
    let Some(state) = drawn.target(before.state.as_deref(), &event.event) else {
        return Ok(());
    };
    let sourced = drawn.machine.source.is_some();
    let mut trail = before.trail;
    trail.push(Step {
        state: state.to_owned(),
        event: event.event,
        at,
        // a third party's step names its subject for readers
        id: sourced.then_some(event.event_id),
        data: event
            .data
            .filter(|data| !data.is_empty())
            .map(Value::Object),
    });
    let agent = Agent {
        state: Some(state.to_owned()),
        steps: before.steps + 1,
        trail: cut(trail, if sourced { TRAIL_SOURCED } else { TRAIL }),
    };
    save(transaction, &event.machine, task, at, &agent)?;
    restate_phase(transaction, machines, task)
}

/// The newest `cap` steps, and the newest step of each pinned event the cap cut off.
fn cut(mut trail: Vec<Step>, cap: usize) -> Vec<Step> {
    let kept = trail.split_off(trail.len().saturating_sub(cap));
    let mut older: Vec<Step> = Vec::new();
    for step in trail {
        if !PINNED.contains(&step.event.as_str())
            || kept.iter().any(|held| held.event == step.event)
        {
            continue;
        }
        match older.iter_mut().find(|held| held.event == step.event) {
            Some(held) => *held = step,
            None => older.push(step),
        }
    }
    older.sort_by(|a, b| a.at.total_cmp(&b.at));
    older.extend(kept);
    older
}

/// The UUID of the row whose key is `?1`, else `?1` itself, the name of a task no row holds.
pub(crate) const NAMED: &str = "coalesce((SELECT id FROM tasks WHERE \"key\" = ?1), ?1)";

fn load(db: &Connection, machine: &str, task: &str) -> Result<Agent, Stop> {
    let query = format!(
        "SELECT s.key, t.steps, t.trail, t.step_data FROM machine_tasks t \
         JOIN machine_states s ON s.id = t.state_id JOIN machines m ON m.id = t.machine_id \
         WHERE m.name = ?2 AND (t.task_id = {NAMED} OR t.run = ?1)"
    );
    let held = db
        .prepare_cached(&query)?
        .query_row([task, machine], |row| {
            let mut trail: Vec<Step> = from_text(2, &row.get::<_, String>(2)?)?;
            if let Some(data) = row.get::<_, Option<String>>(3)? {
                let data: Vec<Option<Value>> = from_text(3, &data)?;
                for (step, data) in trail.iter_mut().zip(data) {
                    step.data = data;
                }
            }
            Ok(Agent {
                state: Some(row.get(0)?),
                steps: row.get(1)?,
                trail,
            })
        })
        .optional()?;
    Ok(held.unwrap_or_default())
}

/// An entry's `time`, a number or its text, in epoch seconds.
pub(crate) fn seconds(time: &Value) -> Option<f64> {
    match time {
        Value::String(text) => text.trim().parse().ok(),
        time => time.as_f64(),
    }
}

/// Whether a Task row holds the UUID `key` names.
pub(crate) fn held(db: &Connection, key: &str) -> rusqlite::Result<bool> {
    db.prepare_cached(&format!(
        "SELECT EXISTS (SELECT 1 FROM tasks WHERE id = {NAMED})"
    ))?
    .query_row([key], |row| row.get(0))
}

/// Give the machine of id `machine` a row for state `key`: one it is drawn with may have none yet.
pub(crate) fn declare_state(db: &Connection, machine: &str, key: &str) -> rusqlite::Result<()> {
    db.prepare_cached(
        "INSERT INTO machine_states (id, machine_id, key, label) VALUES (?1, ?2, ?3, ?3) \
         ON CONFLICT DO NOTHING",
    )?
    .execute(params![Uuid::now_v7().to_string(), machine, key])?;
    Ok(())
}

/// The id of the machine `name`, a row made for a machine no version has been activated for yet.
pub(crate) fn machine_id(db: &Connection, name: &str) -> rusqlite::Result<String> {
    db.prepare_cached("INSERT INTO machines (id, name) VALUES (?1, ?2) ON CONFLICT DO NOTHING")?
        .execute(params![Uuid::now_v7().to_string(), name])?;
    db.prepare_cached("SELECT id FROM machines WHERE name = ?1")?
        .query_row([name], |row| row.get(0))
}

/// Make `agent` the row `machine` holds for `task`: a task's when a Task row holds it, else a run's.
fn save(
    transaction: &Transaction,
    machine: &str,
    task: &str,
    at: f64,
    agent: &Agent,
) -> Result<(), Stop> {
    let machine = machine_id(transaction, machine)?;
    if let Some(state) = &agent.state {
        declare_state(transaction, &machine, state)?;
    }
    let of_task = held(transaction, task)?;
    transaction
        .prepare_cached(&format!(
            "DELETE FROM machine_tasks WHERE machine_id = ?2 AND (task_id = {NAMED} OR run = ?1)"
        ))?
        .execute([task, &machine])?;
    let data: Vec<&Option<Value>> = agent.trail.iter().map(|step| &step.data).collect();
    let data = data
        .iter()
        .any(|data| data.is_some())
        .then(|| to_text(&data));
    let (kind, column, subject) = if of_task {
        ("task", "task_id", NAMED)
    } else {
        ("run", "run", "?1")
    };
    transaction
        .prepare_cached(&format!(
            "INSERT INTO machine_tasks (id, machine_id, state_id, machine_version_id, steps, trail, step_data, \
             active_on, subject_kind, {column}) VALUES (?2, ?3, \
             (SELECT id FROM machine_states WHERE machine_id = ?3 AND key = ?4), \
             (SELECT machine_version_id FROM machine_active WHERE machine_id = ?3), ?5, ?6, ?7, ?8, '{kind}', \
             {subject})"
        ))?
        .execute(params![
            task,
            Uuid::now_v7().to_string(),
            machine,
            agent.state,
            agent.steps,
            to_text(&agent.trail),
            data,
            runs::stored(transaction, at)?,
        ])?;
    Ok(())
}

/// The state a task's row of a machine holds, and when it was last active.
fn row_of(
    db: &Connection,
    machine: &str,
    task: &str,
) -> rusqlite::Result<Option<(String, String)>> {
    db.prepare_cached(
        "SELECT s.key, t.active_on FROM machine_tasks t JOIN machine_states s ON s.id = t.state_id \
         JOIN machines m ON m.id = t.machine_id WHERE m.name = ?1 AND t.task_id = ?2",
    )?
    .query_row([machine, task], |row| Ok((row.get(0)?, row.get(1)?)))
    .optional()
}

/// A working task's phase, substate and skill flow, as `phase_of` reads them from the rows it holds.
struct Card {
    phase: String,
    substate: Option<String>,
    skill: Option<String>,
}

fn phase_of(
    db: &Connection,
    inner: &str,
    drawn: &Drawn,
    uuid: &str,
) -> rusqlite::Result<Option<Card>> {
    let row = row_of(db, inner, uuid)?;
    let mut held = Vec::new();
    for link in drawn.links.iter().filter(|link| link.machine != inner) {
        if let Some(found) = row_of(db, &link.machine, uuid)? {
            held.push((link, found));
        }
    }
    // the links of the row's own state first, then all of them; the first of those equally new
    let here = |state: &str| row.as_ref().is_some_and(|(at, _)| at == state);
    let linked = held.iter().any(|(link, _)| here(&link.state));
    let newest = held
        .into_iter()
        .filter(|(link, _)| !linked || here(&link.state))
        .reduce(|best, next| if next.1.1 > best.1.1 { next } else { best });
    Ok(match newest {
        Some((link, (state, _))) => Some(Card {
            phase: link.state.clone(),
            substate: Some(state),
            skill: Some(link.machine.clone()),
        }),
        None => row.map(|(state, _)| Card {
            phase: state,
            substate: None,
            skill: None,
        }),
    })
}

/// Set the card of task `key` from the machine rows it holds; null off the working lane.
pub(crate) fn restate_phase(
    transaction: &Transaction,
    machines: &mut Machines,
    key: &str,
) -> Result<(), Stop> {
    let held: Option<(String, Option<String>)> = transaction
        .prepare_cached(
            "SELECT t.id, s.key FROM tasks t LEFT JOIN machine_states s ON s.id = t.state_id \
             WHERE t.\"key\" = ?1",
        )?
        .query_row([key], |row| Ok((row.get(0)?, row.get(1)?)))
        .optional()?;
    let (Some((uuid, state)), Some(board)) = (held, machines.drawn(transaction, "board")?) else {
        return Ok(());
    };
    let inner = board.links.first().map(|link| link.machine.clone());
    let drawn: Option<(&String, Rc<Drawn>)> = match &inner {
        Some(name) => machines
            .drawn(transaction, name)?
            .map(|drawn| (name, drawn)),
        None => None,
    };
    let phase = match drawn {
        Some((name, drawn)) if state.as_deref() == board.working() => {
            phase_of(transaction, name, &drawn, &uuid)?
        }
        _ => None,
    };
    let (phase, substate, skill) = match phase {
        Some(found) => (Some(found.phase), found.substate, found.skill),
        None => (None, None, None),
    };
    let state_id = |machine: &str, state: &str| {
        format!(
            "(SELECT s.id FROM machine_states s JOIN machines m ON m.id = s.machine_id \
             WHERE m.name = {machine} AND s.key = {state})"
        )
    };
    transaction
        .prepare_cached(&format!(
            "UPDATE tasks SET phase_id = {}, substate_id = {}, \
             skill_id = (SELECT id FROM machines WHERE name = ?4) WHERE \"key\" = ?1",
            state_id("?2", "?3"),
            state_id("?4", "?5"),
        ))?
        .execute(params![key, inner, phase, skill, substate])?;
    Ok(())
}
