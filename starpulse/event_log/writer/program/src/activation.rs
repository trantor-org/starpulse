//! The machine registry's writes. An activation compiles the definition, checks it against the version it was read
//! over and the tasks standing on the machine, then moves them, its state rows and its active version together.

use starpulse_engine::time::stored;
use std::collections::{BTreeMap, HashMap, HashSet};

use rusqlite::{OptionalExtension, Transaction, params};
use serde::Deserialize;
use serde_json::{Map, Value, json};
use uuid::Uuid;

use crate::create::{mark_done, raise, touched};
use crate::events;
use crate::refusal::{Invalid, repr};
use crate::task_write::now;
use crate::writes::{Stop, from_text, to_text};
use starpulse_machine::Machine;

/// The machine that moves tasks: the only one whose change carries tasks across, and one that cannot be retired.
const BOARD: &str = "board";

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct ActivateMachine {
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
pub(crate) struct RetireMachine {
    machine: String,
    by: String,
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
    pub(crate) fn apply(&self, transaction: &Transaction) -> Result<Value, Stop> {
        let name = self.document.get("name").and_then(Value::as_str);
        let name = name.ok_or_else(|| Stop::Malformed("a machine has a name".to_owned()))?;
        let machine = Machine::parse_json(&Value::Object(self.document.clone()))
            .map_err(|refused| invalid("invalid_machine", format!("{name}: {}", refused.error)))?;
        let states = object(&self.document, "states");
        let held = active(transaction, name)?;
        let digest = self.hash(transaction)?;
        if held != self.base {
            let shown = |hash: &Option<String>| hash.clone().unwrap_or_else(|| "None".to_owned());
            let error = format!(
                "{name}: the active version is {}, not the base {}",
                shown(&held),
                shown(&self.base)
            );
            return Err(invalid("stale_base", error));
        }
        if held.as_ref() == Some(&digest) {
            index(transaction, name, (&states, &machine), &self.carried)?;
            if !self.by.is_empty() {
                transaction.execute(
                    "UPDATE machines SET updated_by = ?2 WHERE name = ?1",
                    [name, &self.by],
                )?;
            }
            if name == BOARD {
                resolve_held(transaction, &states)?;
            }
            return Ok(json!(digest));
        }
        let live = if name == BOARD {
            standing(transaction)?
        } else {
            Vec::new()
        };
        let mapping = self.mapping(&states, &live);
        check_mapping(name, &mapping, &states, &live)?;
        check_parents(transaction, name, &self.document)?;
        let first = self.record(transaction, name, &digest, held.as_deref())?;
        index(transaction, name, (&states, &machine), &self.carried)?;
        transaction.execute(
            "UPDATE machines SET updated_by = ?2, created_by = iif(?3, ?2, created_by) WHERE name = ?1",
            params![name, self.by, first],
        )?;
        for task in &live {
            if let Some(to) = mapping.get(&task.state).filter(|to| **to != task.state) {
                self.remap(transaction, task, to, (&states, &machine))?;
            }
        }
        self.announce(transaction, &digest)?;
        if name == BOARD {
            resolve_held(transaction, &states)?;
        }
        Ok(json!(digest))
    }

    fn hash(&self, transaction: &Transaction) -> rusqlite::Result<String> {
        let kept: Option<Value> = transaction
            .query_row(
                "SELECT document FROM machine_versions WHERE hash = ?1",
                [&self.digest],
                |row| from_text(0, &row.get::<_, String>(0)?),
            )
            .optional()?;
        let same = kept.is_none_or(|kept| kept.as_object() == Some(&self.document));
        Ok(if same { &self.digest } else { &self.alternate }.clone())
    }

    /// Where each state the version drops goes: a held label it declares, then its declared `migrations`.
    fn mapping(&self, states: &Map<String, Value>, live: &[Live]) -> HashMap<String, String> {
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
        for (old, new) in object(&self.document, "migrations") {
            mapping.insert(old, new.as_str().unwrap_or_default().to_owned());
        }
        mapping
    }

    /// Make `digest` active in place of `held`; whether it is the machine's first version.
    fn record(
        &self,
        transaction: &Transaction,
        name: &str,
        digest: &str,
        held: Option<&str>,
    ) -> Result<bool, Stop> {
        let machine = events::machine_id(transaction, name)?;
        let first: bool = transaction.query_row(
            "SELECT NOT EXISTS (SELECT 1 FROM machine_versions WHERE machine_id = ?1)",
            [&machine],
            |row| row.get(0),
        )?;
        let at = stored(transaction, now())?;
        let found: Option<(String, String)> = transaction
            .query_row(
                "SELECT id, machine_id FROM machine_versions WHERE hash = ?1",
                [digest],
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
                transaction.execute(
                    "INSERT INTO machine_versions (id, hash, machine_id, document, created_on) \
                     VALUES (?1, ?2, ?3, ?4, ?5)",
                    params![version, digest, machine, to_text(&self.document), at],
                )?;
                version
            }
        };
        if held.is_none() {
            transaction.execute(
                "INSERT INTO machine_active (id, machine_id, machine_version_id, activated_on) VALUES (?1, ?2, ?3, ?4)",
                params![Uuid::now_v7().to_string(), machine, version, at],
            )?;
        } else {
            transaction.execute(
                "UPDATE machine_active SET machine_version_id = ?2, activated_on = ?3 WHERE machine_id = ?1",
                params![machine, version, at],
            )?;
        }
        Ok(first)
    }

    /// Move `task` to the state `to`, as folding its `Remapped` event would.
    fn remap(
        &self,
        transaction: &Transaction,
        task: &Live,
        to: &str,
        (states, machine): (&Map<String, Value>, &Machine),
    ) -> Result<(), Stop> {
        let label = states[to]["label"].as_str().unwrap_or(to);
        let role = role_of(machine, to);
        let at = stored(transaction, now())?;
        let version = touched(transaction, &task.uuid, 1, &at, &self.by)?;
        transaction.execute(
            "UPDATE tasks SET state_id = (SELECT s.id FROM machine_states s JOIN machines m ON m.id = s.machine_id \
             WHERE m.name = ?2 AND s.\"key\" = ?3), \
             completed_on = CASE ?4 WHEN 'done' THEN coalesce(completed_on, ?5) WHEN 'final' THEN completed_on END, \
             seed = iif(?4 IS 'done', 'null', seed) WHERE id = ?1",
            params![task.uuid, BOARD, to, role, at],
        )?;
        mark_done(transaction, &task.uuid)?;
        let mut mapping = Map::new();
        mapping.insert(task.label.clone(), json!(label));
        raise(
            transaction,
            ("", "starpulse"),
            (&task.key, &task.uuid),
            &["Remapped".to_owned()],
            vec![(version, "Remapped", json!({ "mapping": mapping }))],
        )?;
        Ok(())
    }

    fn announce(&self, transaction: &Transaction, digest: &str) -> rusqlite::Result<bool> {
        let mut fields = self.activated.clone();
        fields.insert("data".to_owned(), json!({ "hash": digest }));
        let id = format!("machine:events:{}", Uuid::now_v7().simple());
        events::queue(transaction, "machine:events", &id, &fields)
    }
}

impl RetireMachine {
    /// Drop the machine's active version, keeping every version.
    pub(crate) fn apply(&self, transaction: &Transaction) -> Result<Value, Stop> {
        let name = self.machine.as_str();
        if name == BOARD {
            let error = format!("{name}: the machine that moves Tasks cannot be retired");
            return Err(invalid("refused_retire", error));
        }
        if active(transaction, name)?.is_none() {
            return Err(invalid("missing_machine", name.to_owned()));
        }
        let parents: Vec<String> = documents(transaction)?
            .into_iter()
            .filter(|(_, document)| submachines(document).contains(name))
            .map(|(parent, _)| parent)
            .collect();
        if !parents.is_empty() {
            let error = format!("{name}: still a submachine of {}", parents.join(", "));
            return Err(invalid("refused_retire", error));
        }
        transaction.execute(
            "UPDATE machines SET updated_by = ?2, last_version_id = \
             (SELECT machine_version_id FROM machine_active WHERE machine_id = machines.id) WHERE name = ?1",
            [name, &self.by],
        )?;
        transaction.execute(
            "DELETE FROM machine_active WHERE machine_id = (SELECT id FROM machines WHERE name = ?1)",
            [name],
        )?;
        Ok(Value::Bool(true))
    }
}

fn invalid(code: &'static str, error: impl Into<String>) -> Stop {
    Invalid::new(code, error).into()
}

fn object(document: &Map<String, Value>, name: &str) -> Map<String, Value> {
    let held = document.get(name).and_then(Value::as_object);
    held.cloned().unwrap_or_default()
}

/// The hash of the version `machine` runs under, none before its first activation.
fn active(transaction: &Transaction, machine: &str) -> rusqlite::Result<Option<String>> {
    transaction
        .query_row(
            "SELECT v.hash FROM machines m JOIN machine_active a ON a.machine_id = m.id \
             JOIN machine_versions v ON v.id = a.machine_version_id WHERE m.name = ?1",
            [machine],
            |row| row.get(0),
        )
        .optional()
}

/// Each machine's active definition, by name.
fn documents(transaction: &Transaction) -> rusqlite::Result<BTreeMap<String, Value>> {
    let mut held = transaction.prepare(
        "SELECT m.name, v.document FROM machine_active a JOIN machine_versions v ON v.id = a.machine_version_id \
         JOIN machines m ON m.id = a.machine_id",
    )?;
    held.query_map([], |row| {
        Ok((row.get(0)?, from_text(1, &row.get::<_, String>(1)?)?))
    })?
    .collect()
}

fn submachines(document: &Value) -> HashSet<&str> {
    let links = document["submachines"].as_array().into_iter().flatten();
    links.filter_map(|link| link["machine"].as_str()).collect()
}

/// Refuse a document whose `parents` disagree with the active machines whose `submachines` name it. A declared parent
/// with no active version yet is not held against it.
fn check_parents(
    transaction: &Transaction,
    machine: &str,
    document: &Map<String, Value>,
) -> Result<(), Stop> {
    let active = documents(transaction)?;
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

fn standing(transaction: &Transaction) -> rusqlite::Result<Vec<Live>> {
    let mut held = transaction.prepare(
        "SELECT t.id, t.\"key\", s.\"key\", s.label FROM tasks t JOIN machine_states s ON s.id = t.state_id \
         WHERE t.archived_on IS NULL AND s.label != '' ORDER BY length(t.\"key\"), t.\"key\"",
    )?;
    held.query_map([], |row| {
        Ok(Live {
            uuid: row.get(0)?,
            key: row.get(1)?,
            state: row.get(2)?,
            label: row.get(3)?,
        })
    })?
    .collect()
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

fn rows_of(transaction: &Transaction, machine: &str) -> rusqlite::Result<Vec<Row>> {
    let mut held = transaction.prepare(
        "SELECT id, \"key\", label, role FROM machine_states WHERE machine_id = ?1 ORDER BY \"key\"",
    )?;
    held.query_map([machine], |row| {
        Ok(Row {
            id: row.get(0)?,
            key: row.get(1)?,
            label: row.get(2)?,
            role: row.get(3)?,
        })
    })?
    .collect()
}

/// Make `states` the rows of `machine`. A state takes the id it carries, else the one its key held, else a new one; a
/// row of a state `states` lacks stays with no role.
fn index(
    transaction: &Transaction,
    machine: &str,
    (states, compiled): (&Map<String, Value>, &Machine),
    carried: &HashMap<String, String>,
) -> Result<(), Stop> {
    let held_id = events::machine_id(transaction, machine)?;
    let claimed: HashSet<&str> = carried.values().map(String::as_str).collect();
    let taken: bool = transaction.query_row(
        "SELECT EXISTS (SELECT 1 FROM machine_states WHERE id IN (SELECT value FROM json_each(?1)) \
         AND machine_id != ?2)",
        params![to_text(&claimed), held_id],
        |row| row.get(0),
    )?;
    if claimed.len() != carried.len() || taken {
        let error = format!("{machine}: each state's uuid must be its own, held by no other state");
        return Err(invalid("invalid_machine", error));
    }
    let held = rows_of(transaction, &held_id)?;
    for row in &held {
        if carried.get(&row.key).is_some_and(|id| *id != row.id) && named(transaction, &row.id)? {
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
                    transaction.execute(
                        "UPDATE machine_states SET label = ?2, role = ?3 WHERE id = ?1",
                        params![row.id, new.label, new.role],
                    )?;
                }
            }
            _ => {
                transaction.execute("DELETE FROM machine_states WHERE id = ?1", [&row.id])?;
            }
        }
    }
    for row in wanted.iter().filter(|row| !kept.contains(row.id.as_str())) {
        transaction.execute(
            "INSERT INTO machine_states (id, machine_id, \"key\", label, role) VALUES (?1, ?2, ?3, ?4, ?5)",
            params![row.id, held_id, row.key, row.label, row.role],
        )?;
    }
    Ok(())
}

/// Whether any row of the store points at the state `state`.
fn named(transaction: &Transaction, state: &str) -> rusqlite::Result<bool> {
    let mut columns = transaction.prepare(
        "SELECT m.name, f.\"from\" FROM sqlite_master m, pragma_foreign_key_list(m.name) f \
         WHERE m.type = 'table' AND f.\"table\" = 'machine_states' AND f.\"to\" = 'id'",
    )?;
    let columns = columns
        .query_map([], |row| {
            Ok((row.get::<_, String>(0)?, row.get::<_, String>(1)?))
        })?
        .collect::<rusqlite::Result<Vec<_>>>()?;
    for (table, column) in columns {
        let query = format!("SELECT EXISTS (SELECT 1 FROM \"{table}\" WHERE \"{column}\" = ?1)");
        if transaction.query_row(&query, [state], |row| row.get(0))? {
            return Ok(true);
        }
    }
    Ok(false)
}

/// Point each task whose lane is a state row no version declared at the state `states` now names by that row's label.
fn resolve_held(transaction: &Transaction, states: &Map<String, Value>) -> rusqlite::Result<()> {
    let machine = events::machine_id(transaction, BOARD)?;
    let rows = rows_of(transaction, &machine)?;
    let mut names = spelled_names(states);
    for row in &rows {
        for spelled in [&row.key, &row.label] {
            names
                .entry(spelled.to_lowercase())
                .or_insert_with(|| row.key.clone());
        }
    }
    for column in ["state_id", "previous_id"] {
        let mut held = transaction.prepare(&format!(
            "SELECT id, label FROM machine_states WHERE role IS NULL AND id IN (SELECT {column} FROM tasks)"
        ))?;
        let retired = held
            .query_map([], |row| {
                Ok((row.get::<_, String>(0)?, row.get::<_, String>(1)?))
            })?
            .collect::<rusqlite::Result<Vec<_>>>()?;
        for (old, label) in retired {
            let key = names.get(&label.trim().to_lowercase());
            let found = key.and_then(|key| rows.iter().find(|row| row.key == *key));
            if let Some(found) = found.filter(|row| row.id != old) {
                transaction.execute(
                    &format!("UPDATE tasks SET {column} = ?2 WHERE {column} = ?1"),
                    [&old, &found.id],
                )?;
            }
        }
    }
    Ok(())
}
