//! What a policy must hold to be stored, judged over the store as it stands: each refusal is answered as the `code` and
//! fields the API's refusal of that code takes.

use std::collections::{BTreeMap, BTreeSet};

use serde::Deserialize;
use serde_json::{Map, Value, json};
use starpulse_engine::{Stop, Store, bound};
use starpulse_machine::Conditions;
use starpulse_machine::guard::hooks;

use crate::guard::Rules;
use crate::overlaps::overlaps;
use crate::policies::StateRef;
use crate::refusal::repr;

const BOARD: &str = "board";

pub(crate) enum Halt {
    Refused(Value),
    Stop(Stop),
}

impl<T: Into<Stop>> From<T> for Halt {
    fn from(stop: T) -> Self {
        Self::Stop(stop.into())
    }
}

/// What the caller alone knows: the machines it declares and ships, and the names its code holds.
#[derive(Default, Deserialize)]
#[serde(default, deny_unknown_fields)]
pub struct Declared {
    machines: Map<String, Value>,
    adapters: BTreeSet<String>,
    fields: BTreeSet<String>,
    taskless: BTreeSet<String>,
    one_record: BTreeSet<String>,
    /// The kinds of request a task may have pending, which a move rule tests or names as `<kind>_requested`.
    requests: BTreeSet<String>,
    /// The caller holds no machine store: no role is checked, and its machines are the ones it declares alone.
    storeless: bool,
}

/// What a policy that passes leaves to store and to say.
pub(crate) struct Passed {
    pub(crate) states: Vec<StateRef>,
    /// The pairs of rules a server that only reports overlaps logs.
    pub(crate) overlaps: Vec<String>,
}

fn text(value: &Value) -> &str {
    value.as_str().unwrap_or_default()
}

fn items(value: &Value) -> &[Value] {
    value.as_array().map_or(&[], Vec::as_slice)
}

fn keys(db: &dyn Store, table: &str) -> Result<BTreeSet<String>, Halt> {
    let found = db.query_map(
        &format!("SELECT \"key\" FROM {table} WHERE NOT retired"),
        bound![],
        |row| row.get(0),
    )?;
    Ok(found.into_iter().collect())
}

fn meant_once(
    db: &dyn Store,
    name: &str,
    document: &Value,
    others: &[&Value],
    declared: &Declared,
) -> Result<(), Halt> {
    let named: Vec<(&String, &str)> = document["roles"]
        .as_object()
        .into_iter()
        .flatten()
        .filter_map(|(meaning, key)| Some((meaning, key.as_str()?)))
        .collect();
    if named.is_empty() {
        return Ok(());
    }
    if !declared.storeless {
        let listed = keys(db, "roles")?;
        if let Some((_, role)) = named.iter().find(|(_, key)| !listed.contains(*key)) {
            return Err(Halt::Refused(
                json!({"code": "policy_unknown_role", "role": role}),
            ));
        }
    }
    for other in others.iter().filter(|other| other["name"] != name) {
        let taken = named
            .iter()
            .filter(|(meaning, _)| other["roles"].get(meaning.as_str()).is_some())
            .map(|(meaning, _)| *meaning)
            .min();
        if let Some(meaning) = taken {
            return Err(Halt::Refused(json!({
                "code": "policy_meaning_taken", "meaning": meaning, "policy": other["name"],
            })));
        }
    }
    Ok(())
}

/// The `(op, value)` of each clause of the condition group `group` on the task's `field`.
fn clauses<'a>(group: &'a Value, field: &str, found: &mut Vec<(&'a str, &'a Value)>) {
    let blocks = ["all", "any", "none"]
        .iter()
        .find_map(|key| group[*key].as_array());
    for block in blocks.into_iter().flatten() {
        if block.get("subject").is_none() {
            clauses(block, field, found);
        } else if (block["subject"] == "task" || block["subject"] == "task_before")
            && block["field"] == field
        {
            found.push((text(&block["op"]), &block["value"]));
        }
    }
}

/// The values of the task field `field` (`kind` or `type`) that `binding` names by text.
#[must_use]
pub fn named(binding: &Value, field: &str) -> BTreeSet<String> {
    let action = &binding["action"];
    let mut found = Vec::new();
    if action["kind"] == "create_task" {
        found.push(&action[if field == "kind" { "task_kind" } else { "type" }]);
    } else if action["kind"] == "set_task_field" && action["field"] == field {
        found.push(&action["value"]);
    }
    let mut tested = Vec::new();
    clauses(&binding["condition"], field, &mut tested);
    for (op, value) in tested {
        if binding["refuse"].is_null() || matches!(op, "is" | "is_not" | "in") {
            match value {
                Value::Array(values) => found.extend(values),
                value => found.push(value),
            }
        }
    }
    found
        .into_iter()
        .filter_map(|value| value.as_str().map(str::to_owned))
        .collect()
}

fn listed_keys(db: &dyn Store, bindings: &[Value]) -> Result<(), Halt> {
    let (kinds, types) = (keys(db, "task_kinds")?, keys(db, "task_types")?);
    for binding in bindings {
        if let Some(kind) = named(binding, "kind").difference(&kinds).next() {
            return Err(Halt::Refused(json!({
                "code": "binding_unknown_kind", "binding": binding["name"], "kind": kind,
            })));
        }
        let action = &binding["action"];
        let filed = text(&action["type"]);
        if action["kind"] == "create_task" && !filed.is_empty() && !types.contains(filed) {
            return Err(Halt::Refused(json!({
                "code": "binding_unknown_type", "binding": binding["name"], "type": filed,
            })));
        }
    }
    Ok(())
}

fn once(bindings: &[Value]) -> Result<(), Halt> {
    let mut times: BTreeMap<&str, usize> = BTreeMap::new();
    for binding in bindings {
        *times.entry(text(&binding["name"])).or_default() += 1;
    }
    match bindings
        .iter()
        .map(|each| text(&each["name"]))
        .find(|name| times[name] > 1)
    {
        Some(name) => Err(Halt::Refused(
            json!({"code": "binding_twice", "binding": name}),
        )),
        None => Ok(()),
    }
}

fn unloadable(binding: &Value, reason: &str) -> Halt {
    Halt::Refused(json!({
        "code": "binding_rule_unloadable", "binding": binding["name"], "reason": reason,
    }))
}

/// The first write rule the board cannot load, which would stop its next start.
fn loaded(bindings: &[Value]) -> Result<(), Halt> {
    for binding in bindings.iter().filter(|each| !each["refuse"].is_null()) {
        if binding["condition"].is_null() {
            return Err(Halt::Refused(json!({
                "code": "binding_needs_condition", "binding": binding["name"],
            })));
        }
        if let Err(reason) = Rules::load(std::slice::from_ref(binding)) {
            return Err(unloadable(binding, &reason));
        }
    }
    Ok(())
}

fn compiles(bindings: &[Value]) -> Result<(), Halt> {
    let mut conditions = Conditions::default();
    for binding in bindings {
        if !binding["action"].is_null()
            && !binding["condition"].is_null()
            && let Err(reason) = conditions.add(&binding["condition"])
        {
            return Err(unloadable(binding, &reason));
        }
    }
    Ok(())
}

/// Each trigger of each binding, with its binding.
fn triggers(bindings: &[Value]) -> impl Iterator<Item = (&Value, &Value)> {
    bindings
        .iter()
        .flat_map(|binding| hooks(binding).map(move |hook| (binding, hook)))
}

fn taskless(bindings: &[Value], declared: &Declared) -> Result<(), Halt> {
    for (binding, hook) in triggers(bindings) {
        let action = &binding["action"]["kind"];
        let machine = text(&hook["machine"]);
        if hook["point"] != "transition" || !declared.taskless.contains(machine) {
            if action == "create_task" {
                return Err(Halt::Refused(json!({
                    "code": "binding_files_on_task", "binding": binding["name"],
                })));
            }
        } else if !binding["condition"].is_null()
            || !(action == "run_command" || action == "create_task")
        {
            return Err(Halt::Refused(json!({
                "code": "binding_needs_task", "binding": binding["name"], "machine": machine,
            })));
        }
    }
    Ok(())
}

/// Why no move rule can test `condition`, none where one can.
fn untestable(condition: &Value, requests: &BTreeSet<String>) -> Option<String> {
    if condition.get("subject").is_none() {
        let groups = condition.as_object().into_iter().flat_map(Map::values);
        return groups
            .flat_map(items)
            .find_map(|block| untestable(block, requests));
    }
    let subject = text(&condition["subject"]);
    if subject != "task" {
        return Some(format!(
            "a move rule tests the task alone, not the {subject}"
        ));
    }
    let value = &condition["value"];
    let kind = value.as_str().map_or_else(|| repr(value), str::to_owned);
    (condition["field"] == "requests" && condition["op"] == "has" && !requests.contains(&kind))
        .then(|| format!("no request is a {kind}"))
}

fn recorded(bindings: &[Value], declared: &Declared) -> Result<(), Halt> {
    for (binding, hook) in triggers(bindings) {
        let (fact, field) = (text(&hook["fact"]), text(&hook["field"]));
        if hook["point"] == "condition" {
            let requested = fact.strip_suffix("_requested");
            if !fact.is_empty() && !requested.is_some_and(|kind| declared.requests.contains(kind)) {
                return Err(Halt::Refused(json!({
                    "code": "binding_unknown_fact", "binding": binding["name"], "fact": fact,
                })));
            }
            if fact.is_empty()
                && let Some(reason) = untestable(&binding["condition"], &declared.requests)
            {
                return Err(unloadable(binding, &reason));
            }
        }
        if hook["point"] == "task_change" && !declared.fields.contains(field) {
            return Err(Halt::Refused(json!({
                "code": "binding_unknown_field", "binding": binding["name"], "field": field,
            })));
        }
    }
    Ok(())
}

/// A machine a binding names, with the event and the states by hook end it names of it.
struct Named<'a> {
    machine: &'a str,
    event: Option<&'a str>,
    states: Vec<(&'static str, &'a str)>,
}

fn machines_named(binding: &Value) -> Vec<Named<'_>> {
    let mut found = Vec::new();
    for hook in hooks(binding).filter(|hook| hook["point"] == "transition") {
        let ends = ["from", "to"].into_iter();
        found.push(Named {
            machine: text(&hook["machine"]),
            event: hook["event"].as_str(),
            states: ends
                .filter_map(|end| Some((end, hook[end].as_str()?)))
                .collect(),
        });
    }
    let action = &binding["action"];
    let (machine, event) = (text(&action["machine"]), text(&action["event"]));
    if (action["kind"] == "post_event" || action["kind"] == "add_criterion")
        && !machine.is_empty()
        && !event.is_empty()
    {
        // no event for a criterion the word or a sign-off proves
        found.push(Named {
            machine,
            event: Some(event),
            states: Vec::new(),
        });
    }
    found
}

/// The document each machine of `names` runs under: the store's active version of it where the caller holds the
/// machine store, else the caller's.
fn known(
    db: &dyn Store,
    names: &BTreeSet<&str>,
    declared: &Declared,
) -> Result<Map<String, Value>, Halt> {
    let mut found = Map::new();
    for &name in names {
        let held = if declared.storeless {
            Vec::new()
        } else {
            db.query_map(
                "SELECT v.document FROM machine_active a \
                 JOIN machine_versions v ON v.id = a.machine_version_id \
                 JOIN machines m ON m.id = a.machine_id WHERE m.name = ?1",
                bound![name],
                |row| row.get::<String>(0),
            )?
        };
        let document = match held.first() {
            Some(held) => Some(serde_json::from_str(held).map_err(malformed)?),
            None => declared.machines.get(name).cloned(),
        };
        if let Some(document) = document {
            found.insert(name.to_owned(), document);
        }
    }
    Ok(found)
}

#[expect(
    clippy::needless_pass_by_value,
    reason = "`map_err` hands the error over"
)]
pub(crate) fn malformed(error: serde_json::Error) -> Halt {
    Halt::Stop(Stop::Malformed(error.to_string()))
}

/// The state ids the `bindings` name. A machine the store holds no rows of, such as one a file declares, has no ids.
fn resolved(
    db: &dyn Store,
    bindings: &[Value],
    known: &Map<String, Value>,
    declared: &Declared,
) -> Result<Vec<StateRef>, Halt> {
    let mut found = Vec::new();
    for binding in bindings {
        for named in machines_named(binding) {
            let machine = named.machine;
            let Some(drawn) = known.get(machine) else {
                return Err(Halt::Refused(json!({
                    "code": "binding_unknown_machine", "binding": binding["name"], "machine": machine,
                })));
            };
            // `writers: {EVENT: []}` declares an event nothing sends, so a rule on it would wait for ever
            if let Some(event) = named.event
                && (drawn["events"].get(event).is_none()
                    || drawn["writers"][event]
                        .as_array()
                        .is_some_and(Vec::is_empty))
            {
                return Err(Halt::Refused(json!({
                    "code": "binding_unknown_event", "binding": binding["name"], "machine": machine,
                    "event": event,
                })));
            }
            let missing = named
                .states
                .iter()
                .find(|(_, state)| drawn["states"].get(state).is_none());
            if let Some((_, state)) = missing {
                return Err(Halt::Refused(json!({
                    "code": "binding_unknown_state", "binding": binding["name"], "machine": machine,
                    "state": state,
                })));
            }
            for (end, state) in named.states.into_iter().filter(|_| !declared.storeless) {
                let held = db.query_map(
                    "SELECT s.id, s.role FROM machine_states s JOIN machines m ON m.id = s.machine_id \
                     WHERE m.name = ?1 AND s.\"key\" = ?2",
                    bound![machine, state],
                    |row| Ok((row.get::<String>(0)?, row.get::<Option<String>>(1)?)),
                )?;
                let done = |role: &Option<String>| role.as_deref() == Some("done");
                if binding["action"]["kind"] == "await_merge"
                    && !held.iter().any(|(_, role)| done(role))
                {
                    return Err(unloadable(
                        binding,
                        "an await_merge binding names the board's done state",
                    ));
                }
                for (machine_state_id, _) in held {
                    let reference = StateRef {
                        binding: text(&binding["name"]).to_owned(),
                        end: end.to_owned(),
                        machine_state_id,
                    };
                    // two triggers of one binding may name one state
                    if !found.contains(&reference) {
                        found.push(reference);
                    }
                }
            }
        }
    }
    Ok(found)
}

/// Judge `document` as the version of the policy `name` beside the `others` that govern.
pub(crate) fn checked(
    db: &dyn Store,
    name: &str,
    document: &Value,
    others: &[&Value],
    declared: &Declared,
    report_overlaps: bool,
) -> Result<Passed, Halt> {
    let required = items(&document["requires"]).iter().map(text);
    if let Some(adapter) = required
        .into_iter()
        .find(|each| !declared.adapters.contains(*each))
    {
        return Err(Halt::Refused(
            json!({"code": "policy_unknown_adapter", "adapter": adapter}),
        ));
    }
    meant_once(db, name, document, others, declared)?;
    let bindings = items(&document["bindings"]);
    listed_keys(db, bindings)?;
    once(bindings)?;
    loaded(bindings)?;
    compiles(bindings)?;
    taskless(bindings, declared)?;
    recorded(bindings, declared)?;
    let mut drawn: BTreeSet<&str> = bindings
        .iter()
        .flat_map(machines_named)
        .map(|named| named.machine)
        .collect();
    drawn.insert(BOARD);
    let known = known(db, &drawn, declared)?;
    let states = resolved(db, bindings, &known, declared)?;
    let mut policies = vec![document];
    policies.extend(others.iter().filter(|other| other["name"] != name));
    let pairs: Vec<String> = overlaps(
        &policies,
        known.get(BOARD),
        &declared.one_record,
        Some(name),
    )
    .iter()
    .map(ToString::to_string)
    .collect();
    if !pairs.is_empty() && !report_overlaps {
        return Err(Halt::Refused(
            json!({"code": "bindings_overlap", "pairs": pairs}),
        ));
    }
    Ok(Passed {
        states,
        overlaps: pairs,
    })
}
