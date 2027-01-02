//! The machine registry's writes. An activation compiles the definition, checks it against the version it was read
//! over and the tasks standing on the machine, then moves them, its state rows and its active version together. They
//! live with the Board's rules, since the tasks an activation moves are the Board's.

use std::collections::{BTreeMap, HashMap, HashSet};

use rusqlite::OptionalExtension;
use rusqlite::types::Value as Sql;
use serde::Deserialize;
use serde_json::{Map, Value, json};
use uuid::Uuid;

use crate::create::{mark_done, raise, restate_met, touched};
use crate::milestones::restate_closed;
use crate::save::place;
use crate::task_write::now;
use starpulse_engine::refusal::{Invalid, repr};
use starpulse_engine::state_changes;
use starpulse_engine::time::stored;
use starpulse_engine::{Stop, Store, bound, from_text, machine_id, outbox, to_text};
use starpulse_machine::Machine;

/// The machine that moves tasks: the only one whose change carries tasks across, and one that cannot be retired.
const BOARD: &str = "board";

/// Fills `board_ends` from the active Board version: each state it names in `rests`, then each it marks final; a state
/// that is both keeps its first place. `CROSS JOIN` keeps the document scan outside the state lookup: the planner else
/// parses the document once per state. `state_rows._STORE_ENDS` is the same statement.
const STORE_ENDS: &str = "INSERT OR IGNORE INTO board_ends (id, rests, position) \
    SELECT s.id, 1, r.\"key\" FROM machines m JOIN machine_active a ON a.machine_id = m.id \
    JOIN machine_versions v ON v.id = a.machine_version_id, json_each(v.document, '$.rests') AS r \
    CROSS JOIN machine_states s ON s.machine_id = m.id AND s.\"key\" = r.value WHERE m.name = 'board' \
    UNION ALL SELECT s.id, 0, j.id FROM machines m JOIN machine_active a ON a.machine_id = m.id \
    JOIN machine_versions v ON v.id = a.machine_version_id, json_each(v.document, '$.states') AS j \
    CROSS JOIN machine_states s ON s.machine_id = m.id AND s.\"key\" = j.key \
    WHERE m.name = 'board' AND json_extract(j.value, '$.final') ORDER BY 2 DESC, 3";

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ActivateMachine {
    /// The definition without its states' ids, and the id each state that names one carries.
    document: Map<String, Value>,
    carried: HashMap<String, String>,
    /// The version's hash, and the one it takes when another document is kept under that.
    digest: String,
    alternate: String,
    /// The version the caller read as active, none for a create.
    base: Option<String>,
    /// The activation's event, whose hash this write fills in.
    activated: Map<String, Value>,
    by: String,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct RetireMachine {
    machine: String,
    by: String,
    reason: Option<String>,
}

/// An unarchived task standing on the board machine: its ids, and the key and label of its state.
struct Live {
    uuid: String,
    key: String,
    state: String,
    label: String,
}

impl ActivateMachine {
    /// Make the document the active version of its machine, answering its hash.
    ///
    /// # Errors
    /// A definition that does not compile, a base another version replaced, a task no mapping carries across, or what
    /// the store answers.
    pub fn apply(&self, db: &dyn Store) -> Result<Value, Stop> {
        let name = self.document.get("name").and_then(Value::as_str);
        let name = name.ok_or_else(|| Stop::Malformed("a machine has a name".to_owned()))?;
        let machine = Machine::parse_json(&Value::Object(self.document.clone()))
            .map_err(|refused| invalid("invalid_machine", format!("{name}: {}", refused.error)))?;
        let states = object(&self.document, "states");
        let held = active(db, name)?;
        let digest = self.hash(db)?;
        if held != self.base {
            let shown = |hash: &Option<String>| hash.clone().unwrap_or_else(|| "None".to_owned());
            let error = format!(
                "{name}: the active version is {}, not the base {}",
                shown(&held),
                shown(&self.base)
            );
            return Err(invalid("stale_base", error));
        }
        check_roles(db, name, &states)?;
        if held.as_ref() == Some(&digest) {
            index(db, name, (&states, &machine), &self.carried)?;
            if !self.by.is_empty() {
                db.execute(
                    "UPDATE machines SET updated_by = ?2 WHERE name = ?1",
                    bound![name, self.by.as_str()],
                )?;
            }
            if name == BOARD {
                resolve_held(db, &states)?;
            }
            return Ok(json!(digest));
        }
        let live = if name == BOARD {
            standing(db)?
        } else {
            Vec::new()
        };
        let mapping = mapping_of(&self.document, &states, &live);
        check_mapping(name, &mapping, &states, &live)?;
        check_parents(db, name, &self.document)?;
        let first = self.record(db, name, &digest, held.as_deref())?;
        index(db, name, (&states, &machine), &self.carried)?;
        db.execute(
            "UPDATE machines SET updated_by = ?2, created_by = iif(?3, ?2, created_by), archive_reason = NULL \
             WHERE name = ?1",
            bound![name, self.by.as_str(), first],
        )?;
        for task in &live {
            if let Some(to) = mapping.get(&task.state).filter(|to| **to != task.state) {
                self.remap(db, task, to, (&states, &machine))?;
            }
        }
        self.announce(db, &digest)?;
        if name == BOARD {
            resolve_held(db, &states)?;
            restate_met(db, None)?; // an end can change under a task that does not move
            restate_closed(db)?;
        }
        Ok(json!(digest))
    }

    fn hash(&self, db: &dyn Store) -> rusqlite::Result<String> {
        let kept: Option<Value> = db
            .query_row(
                "SELECT document FROM machine_versions WHERE hash = ?1",
                bound![self.digest.as_str()],
                |row| from_text(0, &row.get::<String>(0)?),
            )
            .optional()?;
        let same = kept.is_none_or(|kept| kept.as_object() == Some(&self.document));
        Ok(if same { &self.digest } else { &self.alternate }.clone())
    }

    /// Make `digest` active in place of `held`; whether it is the machine's first version.
    fn record(
        &self,
        db: &dyn Store,
        name: &str,
        digest: &str,
        held: Option<&str>,
    ) -> Result<bool, Stop> {
        let machine = machine_id(db, name)?;
        let first: bool = db.query_row(
            "SELECT NOT EXISTS (SELECT 1 FROM machine_versions WHERE machine_id = ?1)",
            bound![machine.as_str()],
            |row| row.get(0),
        )?;
        let at = stored(db, now())?;
        let found: Option<(String, String)> = db
            .query_row(
                "SELECT id, machine_id FROM machine_versions WHERE hash = ?1",
                bound![digest],
                |row| Ok((row.get(0)?, row.get(1)?)),
            )
            .optional()?;
        let version = match found {
            Some((version, owner)) if owner == machine => version,
            Some(_) => {
                let error = format!("{name}: another machine holds the version {digest}");
                return Err(invalid("stale_base", error));
            }
            None => {
                let version = Uuid::now_v7().to_string();
                db.execute(
                    "INSERT INTO machine_versions (id, hash, machine_id, document, created_on) \
                     VALUES (?1, ?2, ?3, ?4, ?5)",
                    bound![
                        version.as_str(),
                        digest,
                        machine.as_str(),
                        to_text(&self.document),
                        at.as_str(),
                    ],
                )?;
                version
            }
        };
        if held.is_none() {
            db.execute(
                "INSERT INTO machine_active (id, machine_id, machine_version_id, activated_on) VALUES (?1, ?2, ?3, ?4)",
                bound![Uuid::now_v7().to_string(), machine, version, at],
            )?;
        } else {
            db.execute(
                "UPDATE machine_active SET machine_version_id = ?2, activated_on = ?3 WHERE machine_id = ?1",
                bound![machine, version, at],
            )?;
        }
        Ok(first)
    }

    /// Move `task` to the state `to`, as folding its `Remapped` event would.
    fn remap(
        &self,
        db: &dyn Store,
        task: &Live,
        to: &str,
        (states, machine): (&Map<String, Value>, &Machine),
    ) -> Result<(), Stop> {
        let label = states[to]["label"].as_str().unwrap_or(to);
        let role = role_of(machine, to);
        let at = stored(db, now())?;
        let before = state_changes::standing(db, &task.uuid)?;
        let version = touched(db, &task.uuid, 1, &at, &self.by)?;
        db.execute(
            "UPDATE tasks SET \
             completed_on = CASE WHEN ?2 IS ?5 THEN completed_on WHEN ?4 THEN coalesce(completed_on, ?3) END, \
             seed = iif(?4 AND ?2 IS NOT ?5, 'null', seed) WHERE id = ?1",
            bound![
                task.uuid.as_str(),
                role.map(str::to_owned),
                at,
                machine.ends(to),
                starpulse_contracts::role!(final)
            ],
        )?;
        let state = db.query_row(
            "SELECT s.id FROM machine_states s JOIN machines m ON m.id = s.machine_id \
             WHERE m.name = ?1 AND s.\"key\" = ?2",
            bound![BOARD, to],
            |row| row.get::<Option<String>>(0),
        )?;
        place(db, &task.uuid, state.map_or(Sql::Null, Sql::Text))?;
        mark_done(db, &task.uuid)?;
        let by = ("starpulse", self.by.as_str());
        state_changes::record(db, &task.uuid, before.as_ref(), by, &["Remapped"])?;
        let mut mapping = Map::new();
        mapping.insert(task.label.clone(), json!(label));
        raise(
            db,
            ("", "starpulse"),
            (&task.key, &task.uuid),
            &["Remapped".to_owned()],
            vec![(version, "Remapped", json!({ "mapping": mapping }))],
        )?;
        Ok(())
    }

    fn announce(&self, db: &dyn Store, digest: &str) -> rusqlite::Result<bool> {
        let mut fields = self.activated.clone();
        fields.insert("data".to_owned(), json!({ "hash": digest }));
        let id = format!("machine:events:{}", Uuid::now_v7().simple());
        outbox::queue(db, "machine:events", &id, &fields)
    }
}

impl RetireMachine {
    /// Drop the machine's active version, keeping every version.
    ///
    /// # Errors
    /// The board machine, a machine with no active version or one still a submachine, or what the store answers.
    pub fn apply(&self, db: &dyn Store) -> Result<Value, Stop> {
        let name = self.machine.as_str();
        if name == BOARD {
            let error = format!("{name}: the machine that moves Tasks cannot be retired");
            return Err(invalid("refused_retire", error));
        }
        if active(db, name)?.is_none() {
            return Err(invalid("missing_machine", name.to_owned()));
        }
        let parents: Vec<String> = documents(db)?
            .into_iter()
            .filter(|(_, document)| submachines(document).contains(name))
            .map(|(parent, _)| parent)
            .collect();
        if !parents.is_empty() {
            let error = format!("{name}: still a submachine of {}", parents.join(", "));
            return Err(invalid("refused_retire", error));
        }
        db.execute(
            "UPDATE machines SET updated_by = ?2, archive_reason = ?3, last_version_id = \
             (SELECT machine_version_id FROM machine_active WHERE machine_id = machines.id) WHERE name = ?1",
            bound![name, self.by.as_str(), self.reason],
        )?;
        db.execute(
            "DELETE FROM machine_active WHERE machine_id = (SELECT id FROM machines WHERE name = ?1)",
            bound![name],
        )?;
        Ok(Value::Bool(true))
    }
}

/// Refuse the board definition `document` where activating it would leave a standing task without a state.
///
/// # Errors
/// The refusal an activation would make, or what the store answers.
pub fn stranded(db: &dyn Store, document: &Map<String, Value>) -> Result<(), Stop> {
    let states = object(document, "states");
    let live = standing(db)?;
    check_mapping(BOARD, &mapping_of(document, &states, &live), &states, &live)
}

/// Refuses a state whose declared role the role list lacks.
fn check_roles(db: &dyn Store, machine: &str, states: &Map<String, Value>) -> Result<(), Stop> {
    for (key, state) in states {
        let Some(role) = state.get("role").and_then(Value::as_str) else {
            continue;
        };
        let listed: Option<i64> = db
            .query_row(
                "SELECT 1 FROM roles WHERE \"key\" = ?1 AND NOT retired",
                bound![role],
                |row| row.get(0),
            )
            .optional()?;
        if listed.is_none() {
            let error = format!("{machine}: the role list lacks {role}, which state {key} names");
            return Err(invalid("invalid_machine", error));
        }
    }
    Ok(())
}

fn invalid(code: &'static str, error: impl Into<String>) -> Stop {
    Invalid::new(code, error).into()
}

fn object(document: &Map<String, Value>, name: &str) -> Map<String, Value> {
    let held = document.get(name).and_then(Value::as_object);
    held.cloned().unwrap_or_default()
}

/// The hash of the version `machine` runs under, none before its first activation.
fn active(db: &dyn Store, machine: &str) -> rusqlite::Result<Option<String>> {
    db.query_row(
        "SELECT v.hash FROM machines m JOIN machine_active a ON a.machine_id = m.id \
         JOIN machine_versions v ON v.id = a.machine_version_id WHERE m.name = ?1",
        bound![machine],
        |row| row.get(0),
    )
    .optional()
}

/// Each machine's active definition, by name.
fn documents(db: &dyn Store) -> rusqlite::Result<BTreeMap<String, Value>> {
    let held = db.query_map(
        "SELECT m.name, v.document FROM machine_active a JOIN machine_versions v ON v.id = a.machine_version_id \
         JOIN machines m ON m.id = a.machine_id",
        bound![],
        |row| Ok((row.get(0)?, from_text(1, &row.get::<String>(1)?)?)),
    )?;
    Ok(held.into_iter().collect())
}

fn submachines(document: &Value) -> HashSet<&str> {
    let links = document["submachines"].as_array().into_iter().flatten();
    links.filter_map(|link| link["machine"].as_str()).collect()
}

/// Refuse a document whose `parents` disagree with the active machines whose `submachines` name it. A declared parent
/// with no active version yet is not held against it, so a first install may import a child before its parent.
fn check_parents(db: &dyn Store, machine: &str, document: &Map<String, Value>) -> Result<(), Stop> {
    let active = documents(db)?;
    let parents = document.get("parents").and_then(Value::as_array);
    let mut declared: Vec<&str> = parents
        .into_iter()
        .flatten()
        .filter_map(Value::as_str)
        .collect();
    declared.sort_unstable();
    let linked: Vec<&str> = active
        .iter()
        .filter(|(name, other)| *name != machine && submachines(other).contains(machine))
        .map(|(name, _)| name.as_str())
        .collect();
    let absent = declared
        .iter()
        .any(|name| *name != machine && active.contains_key(*name) && !linked.contains(name));
    if !absent && linked.iter().all(|name| declared.contains(name)) {
        return Ok(());
    }
    let error = format!(
        "{machine}: parents {} disagree with the active machines whose submachines name it {}",
        repr(&json!(declared)),
        repr(&json!(linked))
    );
    Err(invalid("invalid_machine", error))
}

fn standing(db: &dyn Store) -> rusqlite::Result<Vec<Live>> {
    db.query_map(
        "SELECT t.id, t.\"key\", s.\"key\", s.label FROM tasks t JOIN machine_states s ON s.id = (SELECT state_id FROM task_lanes WHERE task_id = t.id) \
         WHERE t.archived_on IS NULL AND s.label != '' ORDER BY length(t.\"key\"), t.\"key\"",
        bound![],
        |row| {
            Ok(Live {
                uuid: row.get(0)?,
                key: row.get(1)?,
                state: row.get(2)?,
                label: row.get(3)?,
            })
        },
    )
}

/// Where each state `document` drops goes: a held label it declares, then its declared `migrations`.
fn mapping_of(
    document: &Map<String, Value>,
    states: &Map<String, Value>,
    live: &[Live],
) -> HashMap<String, String> {
    let names = spelled_names(states);
    let mut mapping: HashMap<String, String> = live
        .iter()
        .filter(|task| !states.contains_key(&task.state))
        .filter_map(|task| {
            Some((
                task.state.clone(),
                names.get(&task.state.to_lowercase())?.clone(),
            ))
        })
        .collect();
    for (old, new) in object(document, "migrations") {
        mapping.insert(old, new.as_str().unwrap_or_default().to_owned());
    }
    mapping
}

/// Refuse a mapping into a state the version lacks, then each dropped state a task holds that the mapping omits.
fn check_mapping(
    machine: &str,
    mapping: &HashMap<String, String>,
    states: &Map<String, Value>,
    live: &[Live],
) -> Result<(), Stop> {
    let mut missing: Vec<String> = mapping
        .iter()
        .filter(|(_, new)| !states.contains_key(*new))
        .map(|(old, new)| format!("{old} -> {new}"))
        .collect();
    if !missing.is_empty() {
        missing.sort_unstable();
        let error = format!(
            "{machine}: migrations name States the version lacks: {}",
            missing.join(", ")
        );
        return Err(invalid("invalid_machine", error));
    }
    let mut stranded: BTreeMap<&str, Vec<&str>> = BTreeMap::new();
    for task in live {
        if !states.contains_key(&task.state) && !mapping.contains_key(&task.state) {
            stranded.entry(&task.state).or_default().push(&task.key);
        }
    }
    if stranded.is_empty() {
        return Ok(());
    }
    let held: Vec<String> = stranded
        .iter()
        .map(|(state, tasks)| format!("{state} ({})", tasks.join(", ")))
        .collect();
    let error = format!(
        "{machine}: States dropped with live Tasks and no migrations mapping: {}",
        held.join("; ")
    );
    Err(invalid("stranded_tasks", error))
}

/// The key each of `states` is named by, a key, a label or an alias, in any case.
fn spelled_names(states: &Map<String, Value>) -> HashMap<String, String> {
    let mut names = HashMap::new();
    for key in states.keys() {
        names.insert(key.to_lowercase(), key.clone());
        names.insert(key.replace('_', " ").to_lowercase(), key.clone());
    }
    for (key, body) in states {
        let aliases = body["aliases"].as_array().into_iter().flatten();
        let label = body["label"].as_str().unwrap_or(key);
        for spelled in aliases.filter_map(Value::as_str).chain([label]) {
            names.insert(spelled.to_lowercase(), key.clone());
        }
    }
    names
}

/// The role the compiled machine gives the state `key`.
fn role_of<'a>(machine: &'a Machine, key: &str) -> Option<&'a str> {
    let state = machine.states.iter().find(|state| state.id == key)?;
    state.role.as_deref()
}

struct Row {
    id: String,
    key: String,
    label: String,
    role: Option<String>,
}

fn rows_of(db: &dyn Store, machine: &str) -> rusqlite::Result<Vec<Row>> {
    db.query_map(
        "SELECT id, \"key\", label, role FROM machine_states WHERE machine_id = ?1 ORDER BY \"key\"",
        bound![machine],
        |row| {
            Ok(Row {
                id: row.get(0)?,
                key: row.get(1)?,
                label: row.get(2)?,
                role: row.get(3)?,
            })
        },
    )
}

/// Make `states` the rows of `machine`. A state takes the id it carries, else the one its key held, else a new one; a
/// row of a state `states` lacks stays with no role.
fn index(
    db: &dyn Store,
    machine: &str,
    (states, compiled): (&Map<String, Value>, &Machine),
    carried: &HashMap<String, String>,
) -> Result<(), Stop> {
    let held_id = machine_id(db, machine)?;
    let claimed: HashSet<&str> = carried.values().map(String::as_str).collect();
    let taken: bool = db.query_row(
        "SELECT EXISTS (SELECT 1 FROM machine_states WHERE id IN (SELECT value FROM json_each(?1)) \
         AND machine_id != ?2)",
        bound![to_text(&claimed), held_id.as_str()],
        |row| row.get(0),
    )?;
    if claimed.len() != carried.len() || taken {
        let error = format!("{machine}: each state's uuid must be its own, held by no other state");
        return Err(invalid("invalid_machine", error));
    }
    let held = rows_of(db, &held_id)?;
    for row in &held {
        if carried.get(&row.key).is_some_and(|id| *id != row.id) && named(db, &row.id)? {
            let error = format!(
                "{machine}: the uuid of state {} cannot change while a row names it",
                row.key
            );
            return Err(invalid("invalid_machine", error));
        }
    }
    let mut wanted: Vec<Row> = states
        .iter()
        .map(|(key, body)| {
            let kept = held
                .iter()
                .find(|row| row.key == *key && !claimed.contains(row.id.as_str()));
            let found = carried.get(key).or(kept.map(|row| &row.id));
            Row {
                id: found.map_or_else(|| Uuid::now_v7().to_string(), Clone::clone),
                key: key.clone(),
                label: body["label"].as_str().unwrap_or(key).to_owned(),
                role: role_of(compiled, key).map(str::to_owned),
            }
        })
        .collect();
    let named_ids: HashSet<String> = wanted.iter().map(|row| row.id.clone()).collect();
    let retired = held
        .iter()
        .filter(|row| !named_ids.contains(&row.id) && !states.contains_key(&row.key))
        .map(|row| Row {
            id: row.id.clone(),
            key: row.key.clone(),
            label: row.label.clone(),
            role: None,
        });
    wanted.extend(retired);
    let mut kept = HashSet::new();
    for row in &held {
        match wanted.iter().find(|new| new.id == row.id) {
            Some(new) if new.key == row.key => {
                kept.insert(row.id.as_str());
                if new.label != row.label || new.role != row.role {
                    db.execute(
                        "UPDATE machine_states SET label = ?2, role = ?3 WHERE id = ?1",
                        bound![row.id.as_str(), new.label.as_str(), new.role.clone()],
                    )?;
                }
            }
            _ => {
                db.execute(
                    "DELETE FROM machine_states WHERE id = ?1",
                    bound![row.id.as_str()],
                )?;
            }
        }
    }
    for row in wanted.iter().filter(|row| !kept.contains(row.id.as_str())) {
        db.execute(
            "INSERT INTO machine_states (id, machine_id, \"key\", label, role) VALUES (?1, ?2, ?3, ?4, ?5)",
            bound![
                row.id.as_str(),
                held_id.as_str(),
                row.key.as_str(),
                row.label.as_str(),
                row.role.clone(),
            ],
        )?;
    }
    if machine == BOARD {
        db.execute("DELETE FROM board_ends", bound![])?;
        db.execute(STORE_ENDS, bound![])?;
    }
    Ok(())
}

/// Whether any row of the store points at the state `state`.
fn named(db: &dyn Store, state: &str) -> rusqlite::Result<bool> {
    let columns = db.query_map(
        "SELECT m.name, f.\"from\" FROM sqlite_master m, pragma_foreign_key_list(m.name) f \
         WHERE m.type = 'table' AND f.\"table\" = 'machine_states' AND f.\"to\" = 'id'",
        bound![],
        |row| Ok((row.get::<String>(0)?, row.get::<String>(1)?)),
    )?;
    for (table, column) in columns {
        let query = format!("SELECT EXISTS (SELECT 1 FROM \"{table}\" WHERE \"{column}\" = ?1)");
        if db.query_row(&query, bound![state], |row| row.get(0))? {
            return Ok(true);
        }
    }
    Ok(false)
}

/// Point each task whose lane is a state row no version declared at the state `states` now names by that row's label.
fn resolve_held(db: &dyn Store, states: &Map<String, Value>) -> rusqlite::Result<()> {
    let machine = machine_id(db, BOARD)?;
    let rows = rows_of(db, &machine)?;
    let mut names = spelled_names(states);
    for row in &rows {
        for spelled in [&row.key, &row.label] {
            names
                .entry(spelled.to_lowercase())
                .or_insert_with(|| row.key.clone());
        }
    }
    // `task_lanes` moves each board row it is told of; a task row holds the lane left last itself
    for (column, held) in [("state_id", "task_lanes"), ("previous_id", "tasks")] {
        let retired = db.query_map(
            &format!(
                "SELECT id, label FROM machine_states WHERE role IS NULL AND id IN (SELECT {column} FROM {held})"
            ),
            bound![],
            |row| Ok((row.get::<String>(0)?, row.get::<String>(1)?)),
        )?;
        for (old, label) in retired {
            let key = names.get(&label.trim().to_lowercase());
            let found = key.and_then(|key| rows.iter().find(|row| row.key == *key));
            if let Some(found) = found.filter(|row| row.id != old) {
                let moved = if held == "tasks" {
                    "UPDATE tasks SET previous_id = ?2 WHERE previous_id = ?1"
                } else {
                    "INSERT INTO task_lanes (task_id, state_id, entered_on) \
                     SELECT task_id, ?2, entered_on FROM task_lanes WHERE state_id = ?1"
                };
                db.execute(moved, bound![old.as_str(), found.id.as_str()])?;
            }
        }
    }
    Ok(())
}
