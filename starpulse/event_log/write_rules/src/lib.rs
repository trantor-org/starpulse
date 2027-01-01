//! A `machine:events` entry placed on its task's `machine_tasks` row, folded into the row's state and trail, and a
//! working card's phase. The writer and Python (`event_log/verdicts`) both place through here: the caller's `Store`
//! runs each statement on its own connection, so this crate opens no store.

use std::rc::Rc;

use rusqlite::OptionalExtension;
use serde::{Deserialize, Serialize};
use serde_json::{Map, Value};
use starpulse_engine::holder::end_after_sql;
use starpulse_engine::values::session_state::{ENDED, SETTLED, STOPPED, WORKING};
use starpulse_engine::{
    NAMED, Stop, Store, bound, declare_state, from_text, machine_id, seconds, time, to_text,
};
use uuid::Uuid;

/// The session machine: its event also sets its session's row.
const HARNESS: &str = "harness";
/// How many of a task's latest steps travel with it; a machine a third party moves keeps more.
pub const TRAIL: usize = 12;
pub const TRAIL_SOURCED: usize = 120;
/// The steps a reader needs past the cap, each event's newest.
const PINNED: [&str; 5] = [
    "SESSION_DISPATCHED",
    "SESSION_STARTED",
    "SESSION_ENDED",
    "DELIVER_STARTED",
    "DELIVER_FINISHED",
];

/// The ids of the rows the machine of id `?2` holds for the subject `?1`. Two searches, not one `OR`: with `ANALYZE`'s
/// samples SQLite reads every row of a machine with many instead.
fn subject_rows() -> String {
    format!(
        "SELECT id FROM machine_tasks WHERE machine_id = ?2 AND task_id = {NAMED} \
         UNION ALL SELECT id FROM machine_tasks WHERE machine_id = ?2 AND run = ?1"
    )
}

/// A machine as events are placed on it.
pub trait Drawn {
    /// Where `event` leaves a subject now at `current`, or None when the machine declares it from there nowhere
    /// definite.
    ///
    /// # Errors
    /// When the caller's machine cannot answer.
    fn target(&self, current: Option<&str>, event: &str) -> Result<Option<String>, Stop>;
    /// Whether a third party moves it: its steps name their subject, and more of them are kept.
    fn sourced(&self) -> bool;
    /// Each `(state, machine)` a state of it links to the machine that opens under it.
    fn links(&self) -> Vec<(&str, &str)>;
    /// Whether `state` is one the machine declares final.
    fn terminal(&self, state: &str) -> bool;
}

/// What the caller alone knows of the machines it places on.
pub trait Caller {
    /// The machine `name`, None for one the caller does not draw.
    ///
    /// # Errors
    /// When the caller cannot read it.
    fn drawn(&mut self, name: &str) -> Result<Option<Rc<dyn Drawn>>, Stop>;
    /// The lane working tasks stand in on the Board.
    ///
    /// # Errors
    /// When the caller cannot read it.
    fn working(&mut self) -> Result<Option<String>, Stop>;
    /// Whether `task` is a key of the caller's task scheme.
    ///
    /// # Errors
    /// When the caller cannot judge it.
    fn is_key(&mut self, task: &str) -> Result<bool, Stop>;
}

/// One step of a trail. Its data is stored beside the trail, not in it.
#[derive(Deserialize, Serialize)]
pub struct Step {
    pub state: String,
    pub event: String,
    pub at: f64,
    pub id: Option<String>,
    #[serde(skip)]
    pub data: Option<Value>,
}

/// A task's row of one machine.
#[derive(Default)]
pub struct Agent {
    pub state: Option<String>,
    pub steps: i64,
    pub trail: Vec<Step>,
}

/// A row as it crosses as JSON: its data beside each step of its trail.
#[derive(Clone, Deserialize, Serialize)]
pub struct Row {
    pub state: Option<String>,
    pub steps: i64,
    pub trail: Vec<Entered>,
}

/// One step of its trail: an `id` and `data` only where it has them.
#[derive(Clone, Deserialize, Serialize)]
pub struct Entered {
    pub state: String,
    pub event: String,
    pub at: f64,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub id: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub data: Option<Value>,
}

/// A row a caller folded, and when it was last active.
#[derive(Clone, Deserialize)]
pub struct Kept {
    pub active: f64,
    #[serde(flatten)]
    pub row: Row,
}

impl From<Row> for Agent {
    fn from(row: Row) -> Self {
        Self {
            state: row.state,
            steps: row.steps,
            trail: row
                .trail
                .into_iter()
                .map(|step| Step {
                    state: step.state,
                    event: step.event,
                    at: step.at,
                    id: step.id,
                    data: step.data,
                })
                .collect(),
        }
    }
}

impl From<Agent> for Row {
    fn from(agent: Agent) -> Self {
        Self {
            state: agent.state,
            steps: agent.steps,
            trail: agent
                .trail
                .into_iter()
                .map(|step| Entered {
                    state: step.state,
                    event: step.event,
                    at: step.at,
                    id: step.id,
                    data: step.data,
                })
                .collect(),
        }
    }
}

/// What an event says of the step it takes.
pub struct Event {
    pub event_id: String,
    pub event: String,
    pub at: f64,
    pub data: Option<Map<String, Value>>,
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

/// Place the entry `event_id` just appended with `fields` on its task's row and card, and mark its outbox row, so a
/// replay of it places nothing. An entry that is no machine event, or of a machine the caller does not draw, places
/// nothing. Answers whether this call marked the row.
///
/// # Errors
/// When the store refuses a statement or the caller cannot answer.
pub fn place(
    store: &dyn Store,
    caller: &mut dyn Caller,
    event_id: &str,
    fields: &Map<String, Value>,
) -> Result<bool, Stop> {
    let Ok(entry) = Entry::deserialize(Value::Object(fields.clone())) else {
        return Ok(false);
    };
    let (Some(at), Some(task), true) = (
        seconds(&entry.time),
        entry.task.as_ref().or(entry.run.as_ref()),
        entry.task.is_some() != entry.run.is_some(),
    ) else {
        return Ok(false);
    };
    let session = entry.machine == HARNESS;
    if session {
        session_row(store, &entry, at)?;
    }
    let Some(drawn) = caller.drawn(&entry.machine)? else {
        return Ok(false);
    };
    let marked = store.execute(
        "UPDATE event_outbox SET placed = 1 WHERE event_id = ?1 AND placed IS NOT 1",
        bound![event_id],
    )?;
    // the Board's tasks come from their own writes
    if marked > 0 && entry.machine != "board" && (entry.run.is_some() || caller.is_key(task)?) {
        let event = Event {
            event_id: entry.event_id,
            event: entry.event,
            at,
            data: entry.data,
        };
        let task_only = entry.task.is_some();
        step(
            store,
            caller,
            drawn.as_ref(),
            &entry.machine,
            task,
            task_only,
            event,
        )?;
    }
    Ok(marked > 0)
}

/// Fold `event` into the row `machine` holds for `task`, which is no run's when `of_task`, and restate its card.
fn step(
    store: &dyn Store,
    caller: &mut dyn Caller,
    drawn: &dyn Drawn,
    machine: &str,
    task: &str,
    of_task: bool,
    event: Event,
) -> Result<(), Stop> {
    let session = machine == HARNESS;
    let at = event.at;
    let before = load(store, machine, task)?;
    if session && trails(&before, &event.event, at) {
        return Ok(());
    }
    let Some(agent) = fold(before, drawn, event)? else {
        return Ok(());
    };
    // a session that ran no task leaves no row once it ends
    if session && !of_task && agent.state.as_deref() == Some("ended") {
        return delete(store, &machine_id(store, machine)?, task);
    }
    save(store, machine, task, at, &agent)?;
    if session {
        return Ok(()); // no card reads a session's row
    }
    restate_phase(store, caller, task)
}

/// Whether a session's event at `at` was exported late, so it moves nothing: a tool or skill use older than the newest
/// turn end, or that or a turn end older than the session's end. `starpulse.contracts.sessions.signals.trails` is its twin, by
/// which the bucket's row is folded.
fn trails(before: &Agent, event: &str, at: f64) -> bool {
    let older = |names: &[&str]| {
        before
            .trail
            .iter()
            .any(|step| names.contains(&step.event.as_str()) && at < step.at)
    };
    let trailing = matches!(event, "SKILL_USED" | "TOOL_USED");
    let quiets = matches!(event, "SESSION_STOPPED" | "SESSION_SETTLED");
    (trailing || quiets) && older(&["SESSION_ENDED"])
        || trailing && older(&["SESSION_STOPPED", "SESSION_SETTLED"])
}

/// Make `kept` the row `machine` holds for `task`, unless the store's row is as far along in both its steps and its
/// last activity.
///
/// # Errors
/// When the store refuses a statement or `kept`'s time is no time.
pub fn copy(store: &dyn Store, machine: &str, task: &str, kept: Kept) -> Result<(), Stop> {
    let id = machine_id(store, machine)?;
    let held = store
        .query_row(
            &format!(
                "SELECT steps, active_on FROM machine_tasks WHERE id IN ({})",
                subject_rows()
            ),
            bound![task, id],
            |row| Ok((row.get::<i64>(0)?, row.get::<String>(1)?)),
        )
        .optional()?;
    if let Some((steps, active)) = held
        && kept.row.steps <= steps
        && time::stored(store, kept.active)? <= active
    {
        return Ok(());
    }
    save(store, machine, task, kept.active, &kept.row.into())
}

fn delete(store: &dyn Store, machine: &str, task: &str) -> Result<(), Stop> {
    store.execute(
        &format!("DELETE FROM machine_tasks WHERE id IN ({})", subject_rows()),
        bound![task, machine],
    )?;
    Ok(())
}

/// Set the row of the session a harness event names to the state the event says. An end leaves it `stopped` while its
/// task is open, `ended` once the task is closed or another session replaced it. A settled or stopped row returns to
/// `working` by a start or skill use no older than its settle or end, as one exported late wakes nothing, and by a
/// settle that waits on a job the session still runs. Only rows not `ended` change, so each statement reads the live
/// rows' index.
fn session_row(store: &dyn Store, entry: &Entry, at: f64) -> Result<(), Stop> {
    let named = entry.data.as_ref().and_then(|data| data.get("session"));
    let Some(session) = named.and_then(Value::as_str) else {
        return Ok(());
    };
    let event = match entry.event.as_str() {
        "SESSION_SETTLED" if waits(entry) => "SESSION_STARTED",
        event => event,
    };
    // an event's own time can be another row's end too; the row's own does not count, so a repeat leaves it
    let end = end_after_sql(
        "?2",
        "e.task_id = session_tasks.task_id AND e.id <> session_tasks.id",
    );
    let (set, when) = match event {
        "SESSION_STARTED" | "SKILL_USED" => (
            format!("state = '{WORKING}', ended_on = NULL"),
            format!(
                "state IN ('{SETTLED}', '{STOPPED}') AND ?2 >= max(coalesce(settled_on, ''), coalesce(ended_on, ''))"
            ),
        ),
        "SESSION_SETTLED" => (
            format!("state = '{SETTLED}', settled_on = ?2"),
            "?2 >= coalesce(ended_on, '')".to_owned(),
        ),
        "SESSION_ENDED" => (
            format!(
                "state = CASE WHEN EXISTS (SELECT 1 FROM tasks t WHERE t.id = session_tasks.task_id \
                 AND coalesce(t.completed_on, t.archived_on) IS NOT NULL) THEN '{ENDED}' ELSE '{STOPPED}' END, \
                 ended_on = {end}"
            ),
            "1".to_owned(),
        ),
        "SESSION_REPLACED" => (
            format!("state = '{ENDED}', ended_on = {end}"),
            "1".to_owned(),
        ),
        _ => return Ok(()),
    };
    store.execute(
        &format!(
            "UPDATE session_tasks SET {set} WHERE state <> '{ENDED}' AND {when} AND (session = ?1 OR (harness_ids \
             IS NOT NULL AND EXISTS (SELECT 1 FROM json_each(harness_ids) WHERE value = ?1)))"
        ),
        bound![session, time::stored(store, at)?],
    )?;
    Ok(())
}

/// Whether a settle lists a job the session still runs, which its next settle follows.
fn waits(entry: &Entry) -> bool {
    let listed = entry
        .data
        .as_ref()
        .and_then(|data| data.get("background_tasks"));
    let running = |job: &Value| job.get("status").and_then(Value::as_str) == Some("running");
    listed
        .and_then(Value::as_array)
        .is_some_and(|jobs| jobs.iter().any(running))
}

/// The row `event` leaves a task whose row is `before`, or None when it takes no step: its step is placed already, or
/// the machine declares the event from the task's state nowhere.
///
/// # Errors
/// When the caller's machine cannot answer.
pub fn fold(before: Agent, drawn: &dyn Drawn, event: Event) -> Result<Option<Agent>, Stop> {
    // an event the stream acked appends again when sent again; its step is placed already
    // a step that names its subject is matched by it alone, so two subjects may move at once
    let placed =
        before.trail.iter().any(
            |step| match step.id.as_deref().filter(|id| !id.is_empty()) {
                Some(id) => id == event.event_id,
                None => step.event == event.event && step.at.to_bits() == event.at.to_bits(),
            },
        );
    if placed {
        return Ok(None);
    }
    let Some(state) = drawn.target(before.state.as_deref(), &event.event)? else {
        return Ok(None);
    };
    let sourced = drawn.sourced();
    let mut trail = before.trail;
    trail.push(Step {
        state: state.clone(),
        event: event.event,
        at: event.at,
        // a third party's step names its subject for readers
        id: sourced.then_some(event.event_id),
        data: event
            .data
            .filter(|data| !data.is_empty())
            .map(Value::Object),
    });
    Ok(Some(Agent {
        state: Some(state),
        steps: before.steps + 1,
        trail: cut(trail, if sourced { TRAIL_SOURCED } else { TRAIL }),
    }))
}

/// The newest `cap` steps, and from those the cap cut off the newest step of each pinned event and
/// the step that entered the state the task is in, which times its stay there. A pinned step of an
/// earlier stay in that state can come to read as its start once the steps between are cut.
fn cut(mut trail: Vec<Step>, cap: usize) -> Vec<Step> {
    let state = trail.last().map(|step| step.state.as_str());
    let entry = trail
        .iter()
        .rposition(|step| Some(step.state.as_str()) != state)
        .map_or(0, |left| left + 1);
    let kept = trail.split_off(trail.len().saturating_sub(cap));
    let keeps: Vec<bool> = trail
        .iter()
        .enumerate()
        .map(|(index, step)| {
            let mut later = trail[index + 1..].iter().chain(&kept);
            index == entry
                || PINNED.contains(&step.event.as_str())
                    && !later.any(|held| held.event == step.event)
        })
        .collect();
    let mut older: Vec<Step> = trail
        .into_iter()
        .zip(keeps)
        .filter_map(|(step, keep)| keep.then_some(step))
        .collect();
    older.sort_by(|a, b| a.at.total_cmp(&b.at));
    older.extend(kept);
    older
}

fn load(store: &dyn Store, machine: &str, task: &str) -> Result<Agent, Stop> {
    let query = format!(
        "SELECT s.key, t.steps, t.trail, t.step_data FROM machine_tasks t \
         JOIN machine_states s ON s.id = t.state_id JOIN machines m ON m.id = t.machine_id \
         WHERE m.name = ?2 AND (t.task_id = {NAMED} OR t.run = ?1)"
    );
    let held = store
        .query_row(&query, bound![task, machine], |row| {
            let mut trail: Vec<Step> = from_text(2, &row.get::<String>(2)?)?;
            if let Some(data) = row.get::<Option<String>>(3)? {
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

/// Whether a Task row holds the UUID `key` names.
fn held(store: &dyn Store, key: &str) -> rusqlite::Result<bool> {
    store.query_row(
        &format!("SELECT EXISTS (SELECT 1 FROM tasks WHERE id = {NAMED})"),
        bound![key],
        |row| row.get(0),
    )
}

/// Make `agent` the row `machine` holds for `task`, active at `at`: a task's when a Task row holds it, else a run's.
fn save(store: &dyn Store, machine: &str, task: &str, at: f64, agent: &Agent) -> Result<(), Stop> {
    let machine = machine_id(store, machine)?;
    if let Some(state) = &agent.state {
        declare_state(store, &machine, state)?;
    }
    let of_task = held(store, task)?;
    // a step that keeps the state keeps when the row entered it, and every step the parent state that opened the row,
    // which the store's triggers check against the parent's links and state
    let before = store
        .query_row(
            &format!(
                "SELECT CASE WHEN left_on IS NULL AND state_id = (SELECT id FROM machine_states \
                 WHERE machine_id = ?2 AND key = ?3) THEN entered_on END, parent_state_id \
                 FROM machine_tasks WHERE id IN ({})",
                subject_rows()
            ),
            bound![task, machine, agent.state],
            |row| Ok((row.get::<Option<String>>(0)?, row.get::<Option<String>>(1)?)),
        )
        .optional()?;
    let (entered, opener) = before.unwrap_or_default();
    delete(store, &machine, task)?;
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
    store.execute(
        &format!(
            "INSERT INTO machine_tasks (id, machine_id, state_id, machine_version_id, steps, trail, step_data, \
             active_on, entered_on, parent_state_id, subject_kind, {column}) VALUES (?2, ?3, \
             (SELECT id FROM machine_states WHERE machine_id = ?3 AND key = ?4), \
             (SELECT machine_version_id FROM machine_active WHERE machine_id = ?3), ?5, ?6, ?7, ?8, \
             coalesce(?9, ?8), ?10, '{kind}', {subject})"
        ),
        bound![
            task,
            Uuid::now_v7().to_string(),
            machine,
            agent.state,
            agent.steps,
            to_text(&agent.trail),
            data,
            time::stored(store, at)?,
            entered,
            opener,
        ],
    )?;
    Ok(())
}

/// The state a task's row of a machine holds, and when it was last active.
fn row_of(
    store: &dyn Store,
    machine: &str,
    task: &str,
) -> rusqlite::Result<Option<(String, String)>> {
    store
        .query_row(
            "SELECT s.key, t.active_on FROM machine_tasks t JOIN machine_states s ON s.id = t.state_id \
             JOIN machines m ON m.id = t.machine_id WHERE m.name = ?1 AND t.task_id = ?2",
            bound![machine, task],
            |row| Ok((row.get(0)?, row.get(1)?)),
        )
        .optional()
}

/// A working task's phase, substate and skill flow, as they are read from the rows it holds, and when the row that
/// names the phase was last active.
struct Card {
    phase: String,
    substate: Option<String>,
    skill: Option<String>,
    active: String,
}

fn phase_of(
    store: &dyn Store,
    inner: &str,
    drawn: &dyn Drawn,
    uuid: &str,
    entered: &str,
) -> rusqlite::Result<Option<Card>> {
    let row = row_of(store, inner, uuid)?;
    let mut held = Vec::new();
    for (state, machine) in drawn.links() {
        if machine != inner
            && let Some(found) = row_of(store, machine, uuid)?
        {
            held.push((state, machine, found));
        }
    }
    // The phase machine's row names the phase, unless it finished with the task before this stay
    let stands = row
        .as_ref()
        .filter(|(state, at)| !drawn.terminal(state) || at.as_str() >= entered);
    let newest = held
        .into_iter()
        .filter(|(state, ..)| stands.is_none_or(|(at, _)| at == state))
        .reduce(|best, next| if next.2.1 > best.2.1 { next } else { best });
    Ok(match newest {
        Some((phase, machine, (state, active))) => Some(Card {
            phase: phase.to_owned(),
            substate: Some(state),
            skill: Some(machine.to_owned()),
            // a phase entered again is newer than its step machine's row from the earlier stay
            active: stands.map_or(active.clone(), |(_, when)| when.clone().max(active)),
        }),
        None => match row {
            Some(found) => Some(found),
            None => first_of_path(store, inner, uuid)?.zip(Some(entered.to_owned())),
        }
        .map(|(phase, active)| Card {
            phase,
            substate: None,
            skill: None,
            active,
        }),
    })
}

/// The first phase of the task's kind's path that `machine` holds; None where it holds none of it.
fn first_of_path(store: &dyn Store, machine: &str, uuid: &str) -> rusqlite::Result<Option<String>> {
    store
        .query_row(
            "SELECT p.phase FROM tasks t JOIN task_kinds k ON k.\"key\" = t.kind \
             JOIN task_kind_paths p ON p.kind_id = k.id \
             JOIN machines m ON m.name = ?1 JOIN machine_states s ON s.machine_id = m.id AND s.\"key\" = p.phase \
             WHERE t.id = ?2 ORDER BY p.position LIMIT 1",
            bound![machine, uuid],
            |row| row.get(0),
        )
        .optional()
}

/// Set the card of task `key` from the machine rows it holds; null off the working lane.
///
/// # Errors
/// When the store refuses a statement or the caller cannot answer.
pub fn restate_phase(store: &dyn Store, caller: &mut dyn Caller, key: &str) -> Result<(), Stop> {
    let held: Option<(String, Option<String>, String)> = store
        .query_row(
            "SELECT t.id, s.key, t.entered_on FROM tasks t LEFT JOIN machine_states s ON s.id = t.state_id \
             WHERE t.\"key\" = ?1",
            bound![key],
            |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?)),
        )
        .optional()?;
    let Some((uuid, state, entered)) = held else {
        return Ok(());
    };
    let Some(board) = caller.drawn("board")? else {
        return Ok(());
    };
    let inner = board.links().first().map(|(_, machine)| *machine);
    let drawn = match inner {
        Some(name) => caller.drawn(name)?.map(|drawn| (name, drawn)),
        None => None,
    };
    let phase = match drawn {
        Some((name, drawn)) if state == caller.working()? => {
            phase_of(store, name, drawn.as_ref(), &uuid, &entered)?
        }
        _ => None,
    };
    let (phase, substate, skill, active) = match phase {
        Some(found) => (
            Some(found.phase),
            found.substate,
            found.skill,
            Some(found.active),
        ),
        None => (None, None, None, None),
    };
    let state_id = |machine: &str, state: &str| {
        format!(
            "(SELECT s.id FROM machine_states s JOIN machines m ON m.id = s.machine_id \
             WHERE m.name = {machine} AND s.key = {state})"
        )
    };
    store.execute(
        &format!(
            "UPDATE tasks SET phase_id = {phase}, substate_id = {substate}, \
             skill_id = (SELECT id FROM machines WHERE name = ?4), \
             phase_entered_on = CASE WHEN phase_id IS {phase} THEN phase_entered_on ELSE ?6 END WHERE \"key\" = ?1",
            phase = state_id("?2", "?3"),
            substate = state_id("?4", "?5"),
        ),
        bound![key, inner.map(str::to_owned), phase, skill, substate, active],
    )?;
    Ok(())
}
