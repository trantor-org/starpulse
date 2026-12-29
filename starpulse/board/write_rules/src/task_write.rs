//! A task write as the writer judges it: the change it makes to the record its row draws (none for a create), under the
//! rules the governing policies bind. It is judged on a connection that writes nothing, and keeps the row version it was
//! judged over.

use crate::request::{counts_merge, struck};
use std::cell::RefCell;
use std::collections::HashMap;
use std::time::{SystemTime, UNIX_EPOCH};

use serde::Deserialize;
use serde_json::{Map, Value, json};
use starpulse_contracts::task_values::{criteria_kind, proof_kind, tier_name};

use crate::board::deduplicated;
use crate::board::{self, Stored};
use crate::guard::{Config, Rules, Task, Verdict};
use crate::refusal::truthy;
use crate::rules::strip;
use crate::{ask_rules, criteria};
use starpulse_engine::{Stop, Store};

/// The named write's record. `changes` name record fields, `comment` adding one; a list or text replaces the held one.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct TaskWrite {
    task: Option<String>,
    actor: String,
    changes: Map<String, Value>,
    board: Config,
    /// The forge's conflict verdicts the caller read, which leave the store.
    #[serde(default)]
    conflicts: HashMap<String, String>,
}

const TEXTS: [&str; 22] = [
    "causedBy",
    "adrNeeded",
    "duplicateSearch",
    "duplicateResolution",
    "id",
    "title",
    "type",
    "priority",
    "impact",
    "urgency",
    "tier",
    "kind",
    "model",
    "effort",
    "milestone",
    "source",
    "follows",
    "assignee",
    "description",
    "plan",
    "notes",
    "finalSummary",
];
const LISTS: [&str; 5] = [
    "labels",
    "dependencies",
    "references",
    "documentation",
    "modifiedFiles",
];
/// Each record field a task file's front matter holds, with the key it holds it under.
const SCALARS: [(&str, &str); 13] = [
    ("title", "title"),
    ("assignee", "assignee"),
    ("type", "type"),
    ("priority", "priority"),
    ("impact", "impact"),
    ("urgency", "urgency"),
    ("milestone", "milestone"),
    ("source", "source"),
    ("adrNeeded", "adr_needed"),
    ("duplicateSearch", "duplicate_search"),
    ("duplicateResolution", "duplicate_resolution"),
    ("follows", "follows"),
    ("causedBy", "caused_by"),
];
const WHOLE: [(&str, &str); 9] = [
    ("kind", "kind"),
    ("size", "size"),
    ("model", "model"),
    ("effort", "effort"),
    ("actorMemory", "actor_memory"),
    ("dependencyKinds", "dependency_kinds"),
    ("startCriteria", "start_criteria"),
    ("ask", "ask"),
    ("stuck", "stuck"),
];
const FRONT_LISTS: [(&str, &str, bool); 6] = [
    ("labels", "labels", false),
    ("dependencies", "dependencies", false),
    ("dependencyNeeds", "dependency_needs", true),
    ("references", "references", true),
    ("documentation", "documentation", true),
    ("modifiedFiles", "modified_files", true),
];

#[must_use]
pub fn now() -> f64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_or(0.0, |since| since.as_secs_f64())
}

fn items<'a>(record: &'a Map<String, Value>, field: &str) -> &'a [Value] {
    record
        .get(field)
        .and_then(Value::as_array)
        .map_or(&[], Vec::as_slice)
}

/// What `fields` put to the operator: the ask of their `stuck` mark, else their `ask`, if either.
fn asked_by(fields: &Map<String, Value>) -> Option<&Value> {
    fields
        .get("stuck")
        .and_then(|stuck| stuck.get("ask"))
        .or_else(|| fields.get("ask"))
        .filter(|ask| truthy(ask))
}

/// The paragraph an ask renders as, empty for none.
fn rendered(ask: &Value) -> String {
    if !truthy(ask) {
        return String::new();
    }
    let text = |key: &str| ask[key].as_str().unwrap_or_default();
    let options: Vec<&str> = ask["options"]
        .as_array()
        .into_iter()
        .flatten()
        .filter_map(Value::as_str)
        .collect();
    format!(
        "{}. Blocker: {}. Options: {}. {}",
        text("happened").trim_end_matches(['.', ' ']),
        text("blocker").trim_end_matches(['.', ' ']),
        options.join("; "),
        text("question")
    )
}

/// `record` with each of `changes` made, or why one is no change a write makes.
fn changed(
    mut record: Map<String, Value>,
    changes: &Map<String, Value>,
    config: &Config,
) -> Result<Map<String, Value>, String> {
    // what the row held, before a change replaces the field with the entries to write
    let held = items(&record, "startCriteria").to_vec();
    let text = |field: &str, value: &Value| match value {
        Value::Null => Ok(String::new()),
        Value::String(text) => Ok(strip(text).to_owned()),
        _ => Err(format!("a task's {field} is text")),
    };
    for (field, value) in changes {
        let name = field.as_str();
        match name {
            "status" => {
                let key = config.key_of(value.as_str().unwrap_or_default());
                let Some(status) = config.statuses.get(&key) else {
                    return Err(format!("{value} is not a status of this board"));
                };
                record.insert(field.clone(), json!(status));
            }
            "comment" => {
                let mut held = items(&record, "comments").to_vec();
                held.push(json!(text(field, value)?));
                record.insert("comments".to_owned(), Value::from(held));
            }
            "size" | "acceptanceCriteria" | "actorMemory" | "ask" | "stuck" | "frozen"
            | "startCriteria" | "risks" | "lensNotes" => {
                record.insert(field.clone(), value.clone());
                // a task holds a stuck mark or an ask, never both
                match name {
                    "ask" => drop(record.remove("stuck")),
                    "stuck" => drop(record.remove("ask")),
                    _ => {}
                }
            }
            _ if TEXTS.contains(&name) => {
                record.insert(field.clone(), json!(text(field, value)?));
            }
            _ if LISTS.contains(&name) => {
                let listed = value.as_array();
                if !listed.is_some_and(|items| items.iter().all(Value::is_string)) {
                    return Err(format!("a task's {field} is a list of text"));
                }
                record.insert(field.clone(), value.clone());
            }
            _ => return Err(format!("no write changes a task's {field}")),
        }
    }
    let ask = asked_by(changes);
    if ask.is_some() || changes.contains_key("startCriteria") {
        let entries = changes
            .get("startCriteria")
            .and_then(Value::as_array)
            .map(Vec::as_slice);
        let stored = criteria::written(&held, entries, ask, now())?;
        record.insert("startCriteria".to_owned(), Value::from(stored));
    }
    Ok(record)
}

/// The front matter a task file would hold for `record`.
pub(crate) fn front_of(record: &Map<String, Value>) -> Map<String, Value> {
    let held = |field: &str| record.get(field).filter(|value| truthy(value));
    let mut front = Map::new();
    front.insert(
        "id".to_owned(),
        record.get("id").cloned().unwrap_or_default(),
    );
    for field in ["uuid", "status"] {
        if let Some(value) = held(field) {
            front.insert(field.to_owned(), value.clone());
        }
    }
    for (field, key) in SCALARS {
        let Some(text) = held(field).and_then(Value::as_str).map(strip) else {
            continue;
        };
        if !text.is_empty() {
            front.insert(key.to_owned(), json!(text));
        }
    }
    // the label alone decides the tier, whatever the stored one says
    if items(record, "labels")
        .iter()
        .any(|label| label == tier_name::REGRESSION)
    {
        front.insert("tier".to_owned(), json!(tier_name::REGRESSION));
    }
    for (field, key) in WHOLE {
        if let Some(value) = held(field) {
            front.insert(key.to_owned(), value.clone());
        }
    }
    if let Some(frozen) = held("frozen") {
        let said = |key: &str| frozen[key].as_str().unwrap_or_default();
        front.insert(
            "frozen".to_owned(),
            json!({ "by": said("by"), "at": said("at"), "reason": said("reason") }),
        );
    }
    for (field, key, optional) in FRONT_LISTS {
        if held(field).is_none() {
            continue;
        }
        let mut listed: Vec<&str> = items(record, field)
            .iter()
            .filter_map(Value::as_str)
            .map(strip)
            .filter(|item| !item.is_empty())
            .collect();
        if field == "references" {
            listed = deduplicated(listed.into_iter());
        }
        if !listed.is_empty() || !optional {
            front.insert(key.to_owned(), json!(listed));
        }
    }
    for (field, key) in [("createdBy", "created_by"), ("aliases", "aliases")] {
        if let Some(value) = held(field) {
            front.insert(key.to_owned(), value.clone());
        }
    }
    front
}

/// The fields of `record` the rules judge beyond its front matter.
pub(crate) fn typed(record: &Map<String, Value>) -> Map<String, Value> {
    let text = |field: &str| {
        record
            .get(field)
            .filter(|value| truthy(value))
            .cloned()
            .unwrap_or_else(|| json!(""))
    };
    let criteria = items(record, "acceptanceCriteria");
    let texts = |kept: fn(&Value) -> bool| {
        criteria
            .iter()
            .filter(|item| kept(item))
            .map(|item| item["text"].clone())
            .collect::<Vec<_>>()
    };
    let open = |item: &Value| !truthy(&item["checked"]) && !struck(item);
    let ask = asked_by(record).unwrap_or(&Value::Null);
    let answer = items(record, "startCriteria")
        .iter()
        .find(|each| each["kind"] == criteria_kind::OPERATOR_ANSWER && truthy(&each["met"]))
        .and_then(|each| each["evidence"].as_str())
        .unwrap_or_default();
    let owed = items(record, "startCriteria")
        .iter()
        .any(|each| each["kind"] == criteria_kind::OPERATOR_ANSWER && !truthy(&each["met"]));
    let lifts = record
        .get("stuck")
        .and_then(|stuck| stuck.get("lifted_by"))
        .cloned()
        .unwrap_or_else(|| json!([]));
    let typed = json!({
        "description": text("description"),
        "plan": text("plan"),
        "notes": text("notes"),
        "needs_attention": rendered(ask),
        "ask_options": ask["options"],
        "stuck_lifts": lifts,
        "operator_answer": answer,
        "owed_answer": if owed { criteria_kind::OPERATOR_ANSWER } else { "" },
        "acceptance_criteria": texts(|_| true),
        "checked_criteria": texts(|item| truthy(&item["checked"])),
        "unchecked_criteria": texts(open),
        "unchecked_word_criteria": criteria
            .iter()
            .filter(|item| open(item) && item["proof"].as_str().is_none_or(|proof| proof == proof_kind::WORD))
            .map(|item| item["text"].clone())
            .collect::<Vec<_>>(),
        "sign_off_criteria": criteria
            .iter()
            .filter(|item| item["proof"] == proof_kind::SIGN_OFF)
            .map(|item| item["text"].clone())
            .collect::<Vec<_>>(),
        "merge_criteria": criteria
            .iter()
            .filter(|item| counts_merge(item))
            .map(|item| item["text"].clone())
            .collect::<Vec<_>>(),
        "risk_names": items(record, "risks")
            .iter()
            .map(|risk| risk["name"].clone())
            .collect::<Vec<_>>(),
        "open_risk_names": items(record, "risks")
            .iter()
            .filter(|risk| risk["state"] == "OPEN")
            .map(|risk| risk["name"].clone())
            .collect::<Vec<_>>(),
        "comments": items(record, "comments"),
    });
    typed.as_object().cloned().unwrap_or_default()
}

/// The body `readable` reads: the description between its markers.
pub(crate) fn body_of(record: &Map<String, Value>) -> String {
    match record
        .get("description")
        .and_then(Value::as_str)
        .filter(|text| !text.is_empty())
    {
        Some(text) => format!(
            "## Description\n\n<!-- SECTION:DESCRIPTION:BEGIN -->\n{}\n<!-- SECTION:DESCRIPTION:END -->\n",
            strip(text)
        ),
        None => String::new(),
    }
}

fn task(record: &Map<String, Value>) -> Task {
    let mut front = front_of(record);
    front.extend(typed(record));
    Task {
        front,
        body: body_of(record),
    }
}

/// What a write was judged to be.
pub struct Judged {
    pub verdict: Verdict,
    pub earlier: Option<Task>,
    pub after: Task,
}

impl TaskWrite {
    /// The write `actor` makes of the stored task `task`.
    #[must_use]
    pub fn edit(task: &str, actor: &str, changes: Map<String, Value>, board: &Config) -> Self {
        Self {
            task: Some(task.to_owned()),
            actor: actor.to_owned(),
            changes,
            board: board.clone(),
            conflicts: HashMap::new(),
        }
    }

    /// The name of the row the write is made over, which a create names by the id it files.
    #[must_use]
    pub fn name(&self) -> &str {
        let filed = || self.changes.get("id").and_then(Value::as_str);
        self.task.as_deref().or_else(filed).unwrap_or_default()
    }

    #[must_use]
    pub fn config(&self) -> &Config {
        &self.board
    }

    pub fn board<'a>(&'a self, db: &'a dyn Store) -> Stored<'a> {
        Stored {
            db,
            config: &self.board,
            conflicts: &self.conflicts,
            failed: RefCell::new(None),
        }
    }

    /// The verdict of `rules` on the write as the store `db` reads stands.
    pub fn judge(&self, db: &dyn Store, rules: &Rules) -> Result<Judged, Stop> {
        let malformed = Stop::Malformed;
        if let Some(task) = &self.task
            && board::archived(db, task)?
        {
            return Err(malformed(format!("{task} is archived; restore it first")));
        }
        let drawn = match &self.task {
            Some(task) => Some(
                board::drawn(db, &self.board, task)?
                    .ok_or_else(|| malformed(format!("{task} is not on the board")))?,
            ),
            None => None,
        };
        let record = drawn.clone().unwrap_or_default();
        let record = changed(record, &self.changes, &self.board).map_err(malformed)?;
        let earlier = drawn.as_ref().map(task);
        let asked = match asked_by(&self.changes) {
            Some(ask) => ask_rules::refusal(ask).map_err(malformed)?,
            None => None,
        };
        let after = Task {
            front: front_of(&record),
            body: body_of(&record),
        };
        let typed = typed(&record);
        let (verdict, after) = if let Some((_, refused)) = asked {
            let mut after = after;
            after.front.extend(typed);
            (Verdict::refused(refused.to_owned()), after)
        } else {
            let board = self.board(db);
            let judged = rules.judge(
                &self.board,
                &board,
                earlier.as_ref(),
                after,
                &typed,
                &self.actor,
            );
            if let Some(error) = board.failed.into_inner() {
                return Err(error.into());
            }
            judged.map_err(malformed)?
        };
        Ok(Judged {
            verdict,
            earlier,
            after,
        })
    }
}
