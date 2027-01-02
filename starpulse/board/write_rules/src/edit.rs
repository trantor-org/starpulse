//! A stored task's field edit or lane move, built from the change alone: the writer reads the task once, makes the
//! change, runs the entry effects, judges the board's rules over the store as it stands and saves the columns,
//! criteria, dependencies and comments that differ. A task that moved past `head` is refused, for the caller to read
//! again. A process no writer serves, and a dry run, make the same edit on the task they read (`EditTask::preview`).

use rusqlite::types::Value as Sql;
use rusqlite::{Connection, Transaction};
use serde::Deserialize;
use serde_json::{Map, Value, json};
use starpulse_contracts::task_values::{criteria_kind, gate, proof_kind, tier_name};
use starpulse_engine::holder::{CLAIMED, hold, holder_sql};
use starpulse_engine::state_changes;
use starpulse_engine::time::stored;
use starpulse_engine::{Stop, Store, to_text};

use crate::board;
use crate::card::Queries;
use crate::create::{
    DOCUMENTS, add_comment, child_rows, document, harness_of, mark_done, newest, raise,
    save_entry_waits,
};
use crate::criteria;
use crate::criterion_rows;
use crate::event_log::EventLog;
use crate::guard::{Config, Task};
use crate::loaded::{Cache, loaded};
use crate::moving::{self, Moved, Moving};
use crate::park::{Halt, Park};
use crate::refusal::{Invalid, truthy};
use crate::relations;
use crate::reopening::{self, Reopening};
use crate::request::{self, Allowed, Request, Standing, numbered, omitted_waits, struck};
use crate::rules::strip;
use crate::save::{entering, judged, milestone_id, same_profile, spelling_of, stale, update_row};
use crate::task_write::{body_of, front_of, now, typed};
use crate::waits::Waits;

/// Who the pushback rule binds no more than it binds a `starpulse/` actor.
pub(crate) const OPERATOR: &str = "operator";
const COMMENT_CAP: usize = 4000;
/// What an archive's comment opens with; with no reason behind it, the rules read it and the task does not keep it.
const ARCHIVED_PREFIX: &str = "Archived:";
/// A comment of merge evidence is recorded once; a hold or flag not again while it is the latest of its kind.
const MERGE_EVIDENCE: &str = "Closed on merge evidence:";
const REPEATED: [&str; 2] = ["Held from Ready:", "Flagged in Waiting:"];
/// The criteria lists, by the kind their rows are saved under.
const CHECKLISTS: [(&str, &str, &str); 2] = [
    ("ac", "acceptanceCriteria", "Acceptance Criteria"),
    ("dod", "definitionOfDone", "Definition of Done"),
];
/// Each record field an edit sets as it is, with the column that holds it.
const COLUMNS: [(&str, &str); 28] = [
    ("title", "title"),
    ("type", "type"),
    ("priority", "priority"),
    ("impact", "impact"),
    ("urgency", "urgency"),
    ("tier", "tier"),
    ("kind", "kind"),
    ("size", "size"),
    ("model", "model"),
    ("effort", "effort"),
    ("milestone", "milestone"),
    ("source", "source"),
    ("follows", "follows"),
    ("causedBy", "caused_by"),
    ("risks", "risks"),
    ("lensNotes", "lens_notes"),
    ("description", "description"),
    ("plan", "plan"),
    ("notes", "notes"),
    ("finalSummary", "final_summary"),
    ("labels", "labels"),
    ("references", "references"),
    ("documentation", "documentation"),
    ("modifiedFiles", "modified_files"),
    ("startCriteria", "start_criteria"),
    ("ask", "ask"),
    ("stuck", "stuck"),
    ("actorMemory", "actor_memory"),
];
/// The fields held as dependency rows, no column of the task.
const DEPENDENCY_ROWS: [(&str, &str); 3] = [
    ("dependencies", "dependencies"),
    ("dependencyNeeds", "dependency_needs"),
    ("dependencyKinds", "dependency_kinds"),
];

#[derive(Clone, Deserialize)]
#[serde(deny_unknown_fields)]
#[expect(
    clippy::struct_excessive_bools,
    reason = "each flag is one field of the write's record"
)]
pub struct EditTask {
    board: Config,
    /// The task's key, and the row version the caller checked the edit against, none for one it read nothing of.
    task: String,
    head: Option<i64>,
    /// The revision of the validation profile the edit's kind, type and description were checked at; an edit that sets
    /// one names the `head` it was checked over.
    profile_revision: i64,
    /// What an API edit that keeps its lane asks to be checked over the task as it stands.
    #[serde(default)]
    request: Option<Request>,
    actor: String,
    /// Who the row names as writer.
    by: String,
    /// The policy actions that led to the write, "" for a person's.
    depth: String,
    /// The record fields the edit sets, each value as its column holds it; a criterion without `n` is new.
    changes: Map<String, Value>,
    #[serde(default)]
    append_notes: Option<String>,
    #[serde(default)]
    comments: Vec<String>,
    /// Whether the last comment the edit adds is a park note.
    #[serde(default)]
    noted: bool,
    /// The `(type, payload)` of each event the write carries beside what it changes: a request of the task actor, its
    /// answer.
    #[serde(default)]
    events: Vec<(String, Value)>,
    #[serde(default)]
    plan_reason: String,
    /// The lanes where work has not begun, and the review lane.
    #[serde(default)]
    unstarted: Vec<String>,
    #[serde(default)]
    review: Option<String>,
    #[serde(default)]
    answer: Option<Map<String, Value>>,
    /// What met or struck each Acceptance Criterion it numbers, which is checked with it unless struck.
    #[serde(default)]
    met: Map<String, Value>,
    #[serde(default)]
    withdraw_ask: bool,
    #[serde(default)]
    clear_stops: bool,
    #[serde(default)]
    drop_waits: Vec<String>,
    /// Whether the edit is judged under no rules, as a comment alone is.
    #[serde(default)]
    ruleless: bool,
    /// The machine event a move is made by.
    #[serde(default)]
    event: String,
    /// Whether the edit is the reopen verb's, whose reason the comment cap does not bind.
    #[serde(default)]
    reopens: bool,
    /// Whether the edit is the move verb's: its move is from the lane the History holds, not the one it is spelled as,
    /// and leaving the waiting lane keeps the ask and stuck mark, which any other edit drops as moot.
    #[serde(default)]
    moves: bool,
    /// Whether the edit takes the task off the board (an archive, retire or complete) or brings it back (a restore).
    #[serde(default)]
    archived: Option<bool>,
    /// The status an archive moves a task outside Done into, none on a board that draws no final lane.
    #[serde(default)]
    final_status: Option<String>,
    /// Whether the task is, or was, in the working lane, so the card's phase is restated.
    #[serde(default)]
    phase: bool,
    #[serde(default)]
    waits: Waits,
    /// A park the write judges and plans over the task as it stands, adding what it writes to the edit.
    #[serde(default)]
    park: Option<Park>,
    /// A lane move, or one asked of the task actor, the write judges and plans over the task as it stands.
    #[serde(default)]
    moving: Option<Moving>,
    /// A reopen the write judges and plans over the task as it stands.
    #[serde(default)]
    reopening: Option<Reopening>,
    /// The key of the lane whose card draws its ask, of an edit that answers the task's card as it leaves it.
    #[serde(default)]
    card: Option<String>,
    /// The queries that draw the card and the etag, of an edit that answers the one or checks the other.
    #[serde(default)]
    queries: Option<Queries>,
}

/// What the store holds of the task beyond the record the rules read.
#[derive(Clone, Default, Deserialize)]
#[serde(default)]
struct Held {
    uuid: String,
    version: i64,
    /// The task's etag, which a process no writer serves reads for a preview.
    etag: Option<String>,
    state: String,
    /// The label of the lane held.
    label: String,
    /// The session the last claim marked, which a claim or release compares against.
    assignee: String,
    /// The task's live session, which an agent session's write is judged against.
    holder: String,
    plan_revisions: i64,
    criteria: Vec<Value>,
    /// Whether a policy holds the task from done until its work merges.
    awaits_merge: bool,
    state_id: Option<String>,
    /// When the task entered its lane, in seconds of the epoch.
    entered: f64,
    state_times: Map<String, Value>,
    archived: bool,
    /// The key and label of the lane left last.
    previous: Option<(String, String)>,
}

/// The record after the edit, and what the edit does to each column.
#[derive(Default)]
struct Made {
    record: Map<String, Value>,
    /// The columns a `FieldsEdited` names.
    fields: Map<String, Value>,
    /// The other columns the events set.
    columns: Map<String, Value>,
    events: Vec<(String, Value)>,
    criteria: Option<Vec<Value>>,
    comments: Vec<String>,
    /// The key and status of the lane a restore returns the task to, before any move.
    returned: Option<(String, String)>,
    /// The key and status of the lane a move enters.
    moved: Option<(String, String)>,
    /// The checklist fields the edit changes.
    lists: Vec<&'static str>,
}

/// The numbers as a refusal lists them.
fn number_list(numbers: impl Iterator<Item = i64>) -> String {
    let numbers: Vec<String> = numbers.map(|n| n.to_string()).collect();
    if numbers.is_empty() {
        "none".to_owned()
    } else {
        numbers.join(", ")
    }
}

fn refused(message: String) -> Stop {
    Invalid::new("edit_refused", message).into()
}

fn items<'a>(record: &'a Map<String, Value>, field: &str) -> &'a [Value] {
    record
        .get(field)
        .and_then(Value::as_array)
        .map_or(&[], Vec::as_slice)
}

fn text<'a>(value: &'a Value, key: &str) -> &'a str {
    value[key].as_str().unwrap_or_default()
}

/// Whether a column holding `held` holds `value` already: an unset text and a null are one.
fn same(held: Option<&Value>, value: &Value) -> bool {
    let blank = |value: &Value| value.is_null() || value == "";
    let held = held.unwrap_or(&Value::Null);
    held == value || (blank(held) && blank(value))
}

/// The proof fields `item` names, none for a word criterion.
fn proof_of(item: &Value) -> Map<String, Value> {
    let keys: &[&str] = match item["proof"].as_str().unwrap_or_default() {
        "" | proof_kind::WORD => &[],
        proof_kind::EVENT => &["proof", "machine", "event"],
        _ => &["proof"],
    };
    keys.iter()
        .map(|key| ((*key).to_owned(), json!(text(item, key))))
        .collect()
}

/// Open each checked criterion of `new` that is not struck, holding nothing that met it, and give the comment listing
/// them with what had; none when it opened none.
fn opened(new: &mut [Value]) -> Option<String> {
    const HEAD: &str = "Reopening cleared these criteria:";
    let closed = |item: &&mut Value| item["checked"] == true && !struck(item);
    let closed: Vec<&mut Value> = new.iter_mut().filter(closed).collect();
    let room = (COMMENT_CAP - HEAD.len())
        .checked_div(closed.len())?
        .saturating_sub(1);
    let mut lines = vec![HEAD.to_owned()];
    for item in closed {
        let met: Value = serde_json::from_str(text(item, "evidence")).unwrap_or_default();
        let refs = met["refs"].as_array().into_iter().flatten();
        let refs: Vec<&str> = refs.filter_map(Value::as_str).collect();
        let by = if met.is_object() {
            let (by, at) = (text(&met, "by"), text(&met, "at"));
            let refs = (!refs.is_empty()).then(|| format!(": {}", refs.join(", ")));
            format!(" (met by {by} at {at}{})", refs.unwrap_or_default())
        } else {
            String::new()
        };
        // the words give way, not what met them
        let words = format!("- #{} {}", item["n"], text(item, "text"));
        let words = words.chars().take(room.saturating_sub(by.chars().count()));
        lines.push(words.chain(by.chars()).take(room).collect());
        item["checked"] = json!(false);
        item["evidence"] = json!("");
    }
    Some(lines.join("\n"))
}

/// The `sent` items of a checklist as rows, and the numbers given to those sent without one. An item that names no proof
/// keeps that of the `old` one of its number.
fn rows_of(kind: &str, sent: &[Value], old: &[Value]) -> (Vec<Value>, Vec<i64>) {
    let number = |item: &Value| item["n"].as_i64();
    let (mut new, mut given) = (Vec::new(), Vec::new());
    for (item, n) in sent.iter().zip(numbered(sent)) {
        if number(item).is_none() {
            given.push(n);
        }
        let named = if truthy(&item["proof"]) {
            Some(item)
        } else {
            old.iter()
                .find(|held| number(item).is_some() && number(held) == number(item))
        };
        let mut row = named.map(proof_of).unwrap_or_default();
        row.extend([
            ("kind".to_owned(), json!(kind)),
            ("n".to_owned(), json!(n)),
            ("text".to_owned(), item["text"].clone()),
            ("checked".to_owned(), item["checked"].clone()),
            ("evidence".to_owned(), json!("")),
        ]);
        new.push(Value::Object(row));
    }
    (new, given)
}

/// The labels `fields` writes that `record` does not hold.
fn added_labels<'a>(record: &Map<String, Value>, fields: &'a Map<String, Value>) -> Vec<&'a Value> {
    let held = record.get("labels").and_then(Value::as_array);
    fields
        .get("labels")
        .and_then(Value::as_array)
        .into_iter()
        .flatten()
        .filter(|label| !held.is_some_and(|held| held.contains(label)))
        .collect()
}

/// The criteria `held` with each Definition of Done entry `done` after them as a new word criterion, but one they hold
/// already, struck or not.
fn with_done(held: &[Value], done: &[Value]) -> Result<Vec<Value>, String> {
    let mut grown = held.to_vec();
    for entry in done {
        if !proof_of(entry).is_empty() {
            return Err("only an Acceptance Criterion names a proof".to_owned());
        }
        let text = entry["text"].as_str().unwrap_or_default().trim();
        let struck = format!("~~{text}~~");
        let holds = |item: &Value| {
            let written = item["text"].as_str().unwrap_or_default().trim();
            proof_of(item).is_empty() && (written == text || written.starts_with(&struck))
        };
        if !grown.iter().any(holds) {
            grown.push(json!({ "text": text, "checked": entry["checked"] == true }));
        }
    }
    Ok(grown)
}

/// The number each of `new` had in `old`, none for a new one: the one of its number and text, else of its text, else of
/// its number when the caller sent that number (one of `given` it did not).
fn continued(old: &[Value], new: &[Value], given: &[i64]) -> Vec<Option<i64>> {
    let mut free: Vec<(i64, &str)> = old
        .iter()
        .map(|held| (held["n"].as_i64().unwrap_or_default(), text(held, "text")))
        .collect();
    let mut was = vec![None; new.len()];
    for pass in 0..3 {
        for (at, entry) in new.iter().enumerate() {
            let n = entry["n"].as_i64().unwrap_or_default();
            let found = free.iter().position(|(held, words)| match pass {
                0 => *held == n && *words == text(entry, "text"),
                1 => *words == text(entry, "text"),
                _ => *held == n && !given.contains(&n),
            });
            if was[at].is_none()
                && let Some(found) = found
            {
                was[at] = Some(free.remove(found).0);
            }
        }
    }
    was
}

/// Whether a policy holds the task of `record` from done until its work merges.
fn awaits_merge(
    db: &Transaction,
    cache: &mut Cache,
    record: &Map<String, Value>,
) -> Result<bool, Stop> {
    let rules = loaded(db, cache)?.map_err(Stop::Malformed)?;
    Ok(rules.awaits_merge(record))
}

impl EditTask {
    /// Make the edit, answering `{version, warnings, declared}` (whether a move declared a state) and the `card` asked
    /// for, or `{refused, ...}` for a wait the store refuses.
    pub fn apply(
        &self,
        db: &Transaction,
        log: &mut dyn EventLog,
        cache: &mut Cache,
    ) -> Result<Value, Stop> {
        // only these are checked against the profile, so only a write of one was checked at a revision and a version
        if ["kind", "type", "description"]
            .iter()
            .any(|field| self.changes.contains_key(*field))
        {
            same_profile(&**db, self.profile_revision)?;
            if self.head.is_none() {
                return Err(Stop::Invalid(Invalid::new(
                    "stale_version",
                    format!(
                        "{}: its kind, type or description was checked over no version",
                        self.task
                    ),
                )));
            }
        }
        if self.park.is_some() {
            return self.parked(db, log, cache);
        }
        if let Some(reopening) = &self.reopening {
            return self.reopen(reopening, db, log, cache);
        }
        let version = board::version(db, &self.task)?;
        if let Some(request) = &self.request
            && request.etag.is_some()
            && request.etag != self.etag(db)?
        {
            return Ok(json!({ "refused": "stale_etag" }));
        }
        if self.request.is_some() && version.is_none() {
            return Ok(json!({ "refused": "not_held" }));
        }
        if self.moving.is_some() {
            return self.moved(db, log, cache);
        }
        if let Some(head) = self.head
            && version != Some(head)
        {
            return Err(stale(&self.task, head, version));
        }
        let gone = || Stop::Malformed(format!("{} is not on the board", self.task));
        let uuid = board::found(db, &self.task)?.ok_or_else(gone)?;
        if let Some(refusal) = self.waits.refusal(db, &self.task)? {
            return Ok(refusal);
        }
        let record = board::drawn(db, &self.board, &self.task)?.ok_or_else(gone)?;
        let held = held(db, uuid)?;
        let allowed = match self.allowed(&record, &held) {
            Ok(allowed) => allowed,
            Err(refusal) => return Ok(refusal),
        };
        let made = self.made(&record, &held, &allowed).map_err(refused)?;
        // a request that changes nothing writes nothing, so no rule judges it
        let idle = self.request.is_some() && made.events.is_empty();
        let warnings = if self.judged_by_rules() && !idle {
            self.judge(db, cache, &record, &made.record)?
        } else {
            Vec::new()
        };
        let (version, declared) = self.save(db, &held, &made)?;
        let working = |request: &Request| request.working.as_deref() == Some(held.state.as_str());
        if self.phase || self.request.as_ref().is_some_and(working) {
            log.restate_phase(db, &self.task)?;
        }
        let mut answer = json!({ "version": version, "warnings": warnings, "declared": declared });
        if self.request.is_some() {
            answer["changed"] = json!(Self::changed(&record, &made));
        }
        if let Some(attention) = &self.card {
            let queries = self.queries.as_ref();
            let card = queries.map(|queries| queries.drawn(db, &self.task, attention));
            answer["card"] = json!(card.transpose()?);
        }
        Ok(answer)
    }

    /// The park of the edit, planned for a process no writer serves over the `record` and `held` state it read and the
    /// store `db`, or `{refused, ...}`.
    ///
    /// # Errors
    ///
    /// The store failed, or the edit names no park.
    pub fn plan(
        &self,
        db: &dyn Store,
        record: &Map<String, Value>,
        held: Value,
    ) -> Result<Value, Stop> {
        let held: Held =
            serde_json::from_value(held).map_err(|error| Stop::Malformed(error.to_string()))?;
        let Some(park) = &self.park else {
            return Err(Stop::Malformed("the edit names no park".to_owned()));
        };
        let holder = (held.state.as_str(), held.holder.as_str());
        match park.planned(db, &self.task, record, holder, held.awaits_merge) {
            Ok(planned) => Ok(json!(planned)),
            Err(Halt::Refused(refusal)) => Ok(refusal),
            Err(Halt::Failed(stop)) => Err(stop),
        }
    }

    /// Plan the park over the task as it stands and make the edit it adds up to, answering as `apply` does with
    /// `parked`, what the task was before; or `{refused, ...}`.
    fn parked(
        &self,
        db: &Transaction,
        log: &mut dyn EventLog,
        cache: &mut Cache,
    ) -> Result<Value, Stop> {
        let Some(park) = &self.park else {
            return Err(Stop::Malformed("the edit names no park".to_owned()));
        };
        let not_held = || Ok(json!({ "refused": "not_held" }));
        let Some(uuid) = board::found(db, &self.task)? else {
            return not_held();
        };
        let Some(record) = board::drawn(db, &self.board, &self.task)? else {
            return not_held();
        };
        let held = held(db, uuid)?;
        if held.archived && self.board.done.as_ref() != Some(&held.state) {
            return not_held();
        }
        let holder = (held.state.as_str(), held.holder.as_str());
        let awaits = awaits_merge(db, cache, &record)?;
        let planned = match park.planned(db, &self.task, &record, holder, awaits) {
            Ok(planned) => planned,
            Err(Halt::Refused(refusal)) => return Ok(refusal),
            Err(Halt::Failed(stop)) => return Err(stop),
        };
        let mut edit = self.clone();
        edit.park = None;
        edit.phase = planned.phase;
        edit.changes.extend(planned.changes);
        edit.comments.insert(0, planned.comment);
        edit.events.extend(planned.events);
        edit.drop_waits.extend(planned.drop_waits);
        edit.withdraw_ask = planned.withdraw_ask;
        edit.ruleless = false;
        let mut answer = edit.apply(db, log, cache)?;
        answer["parked"] = planned.before;
        Ok(answer)
    }

    /// The reopen of the task in the `held` state, its etag now `etag`, over the store `db`, as the edit it adds up
    /// to with the status it lands in, or `{refused, ...}`: the request's own refusals before any about the task.
    fn reopen_planned(
        &self,
        reopening: &Reopening,
        db: &dyn Store,
        etag: Option<&str>,
        held: Option<(&str, &Held)>,
    ) -> Result<(Self, String), Halt> {
        if let Some(refusal) = reopening.refused(etag) {
            return Err(Halt::Refused(refusal));
        }
        let pulls = match held {
            Some((uuid, held)) => reopening::pull_states(db, uuid, held.awaits_merge)?,
            None => Vec::new(),
        };
        let standing = held.map(|(_, held)| reopening::Standing {
            state: &held.state,
            label: self.board.statuses.get(&held.state).unwrap_or(&held.label),
            archived: held.archived,
        });
        let landing = reopening
            .planned(standing.as_ref(), self.board.done.as_deref(), &pulls)
            .map_err(Halt::Refused)?;
        let status = self.board.statuses.get(landing.lane);
        let status = status.cloned().unwrap_or_default();
        let mut edit = self.clone();
        edit.reopening = None;
        edit.changes.insert("status".to_owned(), json!(status));
        edit.phase = landing.working;
        Ok((edit, status))
    }

    /// The status the reopen of the edit lands in, planned for a process no writer serves over the `held` state it read
    /// and the store `db`, as `{status, working}`, or `{refused, ...}`.
    ///
    /// # Errors
    ///
    /// The store failed, or the edit names no reopen.
    pub fn plan_reopen(&self, db: &dyn Store, held: Value) -> Result<Value, Stop> {
        let held: Held =
            serde_json::from_value(held).map_err(|error| Stop::Malformed(error.to_string()))?;
        let Some(reopening) = &self.reopening else {
            return Err(Stop::Malformed("the edit names no reopen".to_owned()));
        };
        let uuid = board::found(db, &self.task)?.unwrap_or_default();
        let etag = held.etag.as_deref();
        match self.reopen_planned(reopening, db, etag, Some((&uuid, &held))) {
            Ok((edit, status)) => Ok(json!({ "status": status, "working": edit.phase })),
            Err(Halt::Refused(refusal)) => Ok(refusal),
            Err(Halt::Failed(stop)) => Err(stop),
        }
    }

    /// The etag the task now holds, none for a write sent without the queries that read it.
    fn etag(&self, db: &Transaction) -> Result<Option<String>, Stop> {
        let queries = self.queries.as_ref();
        let etag = queries.map(|queries| queries.etag(db, &self.task));
        Ok(etag.transpose()?.flatten())
    }

    /// Judge and plan the reopen over the task as it stands and make the edit it adds up to, answering as `apply` does
    /// with `parked`, the status it landed in; or `{refused, ...}`.
    fn reopen(
        &self,
        reopening: &Reopening,
        db: &Transaction,
        log: &mut dyn EventLog,
        cache: &mut Cache,
    ) -> Result<Value, Stop> {
        let etag = self.etag(db)?;
        let mut held = match board::found(db, &self.task)? {
            Some(uuid) => Some((uuid.clone(), held(db, uuid)?)),
            None => None,
        };
        if let (Some((_, held)), Some(record)) =
            (&mut held, board::drawn(db, &self.board, &self.task)?)
        {
            held.awaits_merge = awaits_merge(db, cache, &record)?;
        }
        let held = held.as_ref().map(|(uuid, held)| (uuid.as_str(), held));
        let (edit, status) = match self.reopen_planned(reopening, db, etag.as_deref(), held) {
            Ok(planned) => planned,
            Err(Halt::Refused(refusal)) => return Ok(refusal),
            Err(Halt::Failed(stop)) => return Err(stop),
        };
        let mut answer = edit.apply(db, log, cache)?;
        answer["parked"] = json!({ "status": status });
        Ok(answer)
    }

    /// The edit the move makes over the `record` and `held` state, with its plan, or `{refused, ...}`.
    fn move_planned(
        &self,
        record: &Map<String, Value>,
        held: &Held,
    ) -> Result<(Self, moving::Planned), Value> {
        let Some(moving) = &self.moving else {
            return Err(json!({ "refused": "not_held" }));
        };
        if held.archived && self.board.done.as_ref() != Some(&held.state) {
            return Err(json!({ "refused": "not_held" }));
        }
        let statuses = |lane: &str| {
            let spelled = self.board.statuses.get(lane);
            spelled.map_or_else(|| lane.to_owned(), Clone::clone)
        };
        let standing = Moved {
            task: &self.task,
            actor: &self.actor,
            state: &held.state,
            holder: &held.holder,
            record,
            statuses: &statuses,
        };
        let planned = moving.planned(&standing, &self.changes, &self.comments)?;
        let mut edit = self.clone();
        edit.moving = None;
        edit.changes.clone_from(&planned.changes);
        edit.comments.clone_from(&planned.comments);
        edit.phase |= planned.phase;
        edit.ruleless = edit.ruleless || edit.changes.is_empty();
        let requested = planned.requested.clone();
        edit.events
            .extend(requested.map(|payload| ("LaneRequested".to_owned(), payload)));
        if planned.closing
            && let Some(request) = &mut edit.request
        {
            request.unnoted();
        }
        Ok((edit, planned))
    }

    /// The move of the edit, planned for a process no writer serves over the `record` and `held` state it read, or
    /// `{refused, ...}`.
    ///
    /// # Errors
    ///
    /// The `held` state is not one.
    pub fn plan_move(&self, record: &Map<String, Value>, held: Value) -> Result<Value, String> {
        let held: Held = serde_json::from_value(held).map_err(|error| error.to_string())?;
        if let Some(refusal) = self.stale_etag(&held) {
            return Ok(refusal);
        }
        Ok(self
            .move_planned(record, &held)
            .map_or_else(|refusal| refusal, |(_, planned)| json!(planned)))
    }

    /// Judge and plan the move over the task as it stands and make the edit it adds up to, answering as `apply` does
    /// with `parked`, the request it records; or `{refused, ...}`.
    fn moved(
        &self,
        db: &Transaction,
        log: &mut dyn EventLog,
        cache: &mut Cache,
    ) -> Result<Value, Stop> {
        let not_held = || Ok(json!({ "refused": "not_held" }));
        let Some(uuid) = board::found(db, &self.task)? else {
            return not_held();
        };
        let Some(record) = board::drawn(db, &self.board, &self.task)? else {
            return not_held();
        };
        let held = held(db, uuid)?;
        let (edit, planned) = match self.move_planned(&record, &held) {
            Ok(planned) => planned,
            Err(refusal) => return Ok(refusal),
        };
        let mut warned = Vec::new();
        for each in &planned.trials {
            let mut trial = edit.clone();
            trial.actor.clone_from(&each.actor);
            trial.changes.clone_from(&each.changes);
            if let Some(comments) = &each.comments {
                trial.comments.clone_from(comments);
            }
            trial.board.audit = true;
            trial.ruleless = false;
            let allowed = match trial.allowed(&record, &held) {
                Ok(allowed) => allowed,
                Err(refusal) => return Ok(refusal),
            };
            let made = trial.made(&record, &held, &allowed).map_err(refused)?;
            match trial.judge(db, cache, &record, &made.record) {
                Ok(warnings) if each.warns => warned = warnings,
                Err(Stop::Invalid(_)) if each.warns => {}
                judged => {
                    judged?;
                }
            }
        }
        let mut answer = edit.apply(db, log, cache)?;
        if let Some(warnings) = answer["warnings"].as_array_mut() {
            warnings.splice(0..0, warned.into_iter().map(Value::from));
        }
        answer["parked"] = json!({ "requested": planned.requested });
        Ok(answer)
    }

    /// What the request's checks leave the edit to add, or the refusal; an edit with no request adds what it names.
    fn allowed(&self, record: &Map<String, Value>, held: &Held) -> Result<Allowed, Value> {
        let mut allowed = match &self.request {
            None => Allowed::default(),
            Some(request) => {
                if held.archived && self.board.done.as_ref() != Some(&held.state) {
                    return Err(json!({ "refused": "not_held" }));
                }
                let standing = Standing {
                    task: &self.task,
                    actor: &self.actor,
                    state: &held.state,
                    holder: &held.holder,
                    record,
                    criteria: &held.criteria,
                };
                request.checked(&standing, self.answer.is_some())?
            }
        };
        allowed.met.extend(self.met.clone());
        if self
            .request
            .as_ref()
            .is_some_and(|request| request.lists_waits)
            && let Some(sent) = self.changes.get("startCriteria")
        {
            allowed.drop_waits = omitted_waits(record, sent);
        }
        Ok(allowed)
    }

    /// The record fields `made` changes.
    fn changed<'a>(record: &Map<String, Value>, made: &'a Made) -> Vec<&'a str> {
        let columns = COLUMNS.iter().chain(&DEPENDENCY_ROWS);
        let mut changed: Vec<&str> = columns
            .filter(|(_, column)| made.fields.contains_key(*column))
            .map(|(field, _)| *field)
            .collect();
        changed.extend(made.lists.iter().copied());
        // `status` is no column, and the server records a move's lane only for an edit that names it
        if made.moved.is_some() {
            changed.push("status");
        }
        if record.get("startCriteria") != made.record.get("startCriteria")
            && !changed.contains(&"startCriteria")
        {
            changed.push("startCriteria");
        }
        changed
    }

    /// An archive is judged by its comment alone, and a retire, complete or return to the lane left by no rule.
    fn judged_by_rules(&self) -> bool {
        self.archived.is_none() || !self.ruleless
    }

    /// The warnings of the board's rules on the edit, or why they refuse it.
    fn judge(
        &self,
        db: &Connection,
        cache: &mut Cache,
        before: &Map<String, Value>,
        after: &Map<String, Value>,
    ) -> Result<Vec<String>, Stop> {
        let (earlier, mut drawn) = Self::tasks(before, after);
        if self.noted {
            // so a rule can require that a write leave a park note
            drawn.front.insert("parkNote".to_owned(), Value::Bool(true));
        }
        judged(
            db,
            cache,
            (&self.board, self.ruleless),
            (Some(&earlier), drawn),
            (&typed(after), &self.actor),
        )
    }

    /// The task before and after the edit, as the board's rules read them.
    fn tasks(before: &Map<String, Value>, after: &Map<String, Value>) -> (Task, Task) {
        let drawn = |record: &Map<String, Value>| Task {
            front: front_of(record),
            body: body_of(record),
        };
        let mut earlier = drawn(before);
        earlier.front.extend(typed(before));
        (earlier, drawn(after))
    }

    /// The refusal of a request made over an etag the `held` state has moved past.
    fn stale_etag(&self, held: &Held) -> Option<Value> {
        let sent = self.request.as_ref()?.etag.as_ref()?;
        (held.etag.as_ref() != Some(sent)).then(|| json!({ "refused": "stale_etag" }))
    }

    /// The edit made on the `record` and `held` state its caller read, storing and judging nothing: the events it
    /// appends, and the task before and after as the board's rules judge it.
    ///
    /// # Errors
    ///
    /// Why the task does not take the change.
    pub fn preview(&self, record: &Map<String, Value>, held: Value) -> Result<Value, String> {
        let held: Held = serde_json::from_value(held).map_err(|error| error.to_string())?;
        if let Some(refusal) = self.stale_etag(&held) {
            return Ok(refusal);
        }
        let allowed = match self.allowed(record, &held) {
            Ok(allowed) => allowed,
            Err(refusal) => return Ok(refusal),
        };
        let made = self.made(record, &held, &allowed)?;
        let (earlier, after) = Self::tasks(record, &made.record);
        Ok(json!({
            "events": made.events,
            "judged": self.judged_by_rules() && !(self.request.is_some() && made.events.is_empty()),
            "changed": Self::changed(record, &made),
            "earlier": { "front": earlier.front, "body": earlier.body },
            "after": { "front": after.front, "body": after.body },
            "typed": typed(&made.record),
        }))
    }

    /// The edit made on `record`, or why it is refused.
    fn made(
        &self,
        record: &Map<String, Value>,
        held: &Held,
        allowed: &Allowed,
    ) -> Result<Made, String> {
        // archive means a task should not continue, which a finished one has no use for
        if self.archived == Some(true)
            && !held.archived
            && self.board.done.as_ref() == Some(&held.state)
        {
            return Err("a Done task is not archived: reopen it first".to_owned());
        }
        let mut made = Made {
            record: record.clone(),
            ..Made::default()
        };
        self.set_columns(record, held, &mut made)?;
        self.set_start_criteria(record, held, allowed, &mut made)?;
        // a task leaving the board, or returning to the lane it left, enters no lane
        if self.archived.is_none() || self.target().is_some() {
            self.enter(record, &mut made);
        }
        for (field, column) in COLUMNS {
            let value = made.record.get(field).cloned().unwrap_or(Value::Null);
            if !same(record.get(field), &value) {
                made.fields.insert(column.to_owned(), value);
            }
        }
        for (field, column) in DEPENDENCY_ROWS {
            if let Some(listed) = self.changes.get(field)
                && !same(record.get(field), listed)
            {
                made.record.insert(field.to_owned(), listed.clone());
                made.fields.insert(column.to_owned(), listed.clone());
            }
        }
        if !made.fields.is_empty() {
            let mut changes = json!({ "changes": made.fields });
            let added = added_labels(record, &made.fields);
            if !added.is_empty() {
                changes["labelsAdded"] = json!(added);
            }
            made.events.push(("FieldsEdited".to_owned(), changes));
        }
        self.set_freeze(record, &mut made);
        self.come_back(held, &mut made);
        self.set_lane(record, held, &mut made);
        self.set_checklists(held, &allowed.met, &mut made)?;
        self.set_comments(record, allowed.note.as_ref(), &mut made)?;
        self.set_assignee(held, &mut made);
        if self.noted
            && let Some((_, payload)) = made
                .events
                .iter_mut()
                .rev()
                .find(|(kind, _)| kind == "CommentAdded")
        {
            payload["parkNote"] = json!(true);
        }
        let (was, plan) = (text_of(record, "plan"), text_of(&made.record, "plan"));
        if !self.plan_reason.is_empty() && self.revises(held, was, plan) {
            made.columns
                .insert("plan_revisions".to_owned(), json!(held.plan_revisions + 1));
            made.events.push((
                "PlanRevised".to_owned(),
                json!({ "ordinal": held.plan_revisions + 1, "reason": self.plan_reason }),
            ));
        }
        self.leave_board(held, &mut made);
        made.events.extend(self.events.iter().cloned());
        Ok(made)
    }

    /// A `TaskUnfrozen` of the freeze the edit lifts and a `TaskFrozen` of the one it sets.
    fn set_freeze(&self, record: &Map<String, Value>, made: &mut Made) {
        let Some(sent) = self.changes.get("frozen") else {
            return;
        };
        let held = |value: Option<&Value>| value.filter(|value| truthy(value)).cloned();
        let (was, now) = (held(record.get("frozen")), held(Some(sent)));
        if was == now {
            return;
        }
        let stored = now.clone().unwrap_or(Value::Null);
        made.record.insert("frozen".to_owned(), stored.clone());
        made.columns.insert("frozen".to_owned(), stored);
        made.events
            .extend(was.map(|freeze| ("TaskUnfrozen".to_owned(), freeze)));
        made.events
            .extend(now.map(|freeze| ("TaskFrozen".to_owned(), freeze)));
    }

    /// An archived task comes off the archive: by a restore, out of the final lane into the one it left, or by a move.
    fn come_back(&self, held: &Held, made: &mut Made) {
        let asked = match self.archived {
            Some(archived) => !archived,
            None => self.target().is_some(),
        };
        if !asked || !held.archived {
            return;
        }
        made.columns.insert("archived_on".to_owned(), Value::Null);
        made.events.insert(0, ("Rehydrated".to_owned(), json!({})));
        if self.archived.is_some() && self.board.final_lane.as_ref() == Some(&held.state) {
            made.returned.clone_from(&held.previous);
        }
    }

    /// An archive's `Archived`, which moves the task into the final lane. An archived task holds one already, so it takes
    /// nothing more.
    fn leave_board(&self, held: &Held, made: &mut Made) {
        if self.archived != Some(true) {
            return;
        }
        if held.archived {
            made.events.clear();
            made.comments.clear();
            return;
        }
        made.events.push(("Archived".to_owned(), json!({})));
        if let Some(status) = &self.final_status
            && self.board.final_lane.as_ref() != Some(&held.state)
        {
            made.moved = Some((self.board.key_of(status), status.clone()));
        }
    }

    /// The key of the lane the edit names, none for an edit that names none.
    fn target(&self) -> Option<String> {
        let status = self.changes.get("status").and_then(Value::as_str);
        status.map(|status| self.board.key_of(status))
    }

    /// Fill what entering a lane, or a render approval added in it, draws for the task.
    fn enter(&self, record: &Map<String, Value>, made: &mut Made) {
        let mut earlier = front_of(record);
        earlier.extend(typed(record));
        let front = front_of(&made.record);
        let listed = self
            .changes
            .get("acceptanceCriteria")
            .and_then(Value::as_array);
        let criteria: Vec<Value> = listed
            .map_or_else(|| items(record, "acceptanceCriteria"), Vec::as_slice)
            .iter()
            .map(|item| item["text"].clone())
            .collect();
        for (field, value) in self.board.entered(&front, Some(&earlier), Some(&criteria)) {
            if front.get(&field) != Some(&value) {
                made.record.insert(field, value);
            }
        }
    }

    /// The events of a move.
    fn set_lane(&self, record: &Map<String, Value>, held: &Held, made: &mut Made) {
        let Some(key) = self.target() else {
            return;
        };
        let to = text_of(&made.record, "status");
        let from = match &made.returned {
            Some((_, left)) => left.as_str(),
            None if self.moves => held.label.as_str(),
            None => text_of(record, "status"),
        };
        if from != to {
            let mut payload = json!({ "from": from, "to": to, "state_key": key });
            if !self.event.is_empty() {
                payload["event"] = json!(self.event);
            }
            made.moved = Some((key.clone(), to.to_owned()));
            made.events.push(("Transitioned".to_owned(), payload));
        }
    }

    /// Whether writing `plan` over `was` changes a plan that work began under.
    fn revises(&self, held: &Held, was: &str, plan: &str) -> bool {
        !was.is_empty() && plan != was && !self.unstarted.contains(&held.state)
    }

    fn set_columns(
        &self,
        record: &Map<String, Value>,
        held: &Held,
        made: &mut Made,
    ) -> Result<(), String> {
        if self.changes.contains_key("plan")
            && self.plan_reason.is_empty()
            && self.revises(
                held,
                text_of(record, "plan"),
                text_of(&self.changes, "plan"),
            )
        {
            return Err("the plan needs a reason once work has started: pass --reason".to_owned());
        }
        for (field, value) in &self.changes {
            let column = COLUMNS.iter().any(|(name, _)| name == field) && field != "startCriteria";
            if column || field == "status" {
                made.record.insert(field.clone(), value.clone());
            }
        }
        self.mark_regression(made);
        if let Some(added) = &self.append_notes {
            let notes = text_of(&made.record, "notes");
            let notes = if notes.is_empty() {
                added.clone()
            } else {
                format!("{notes}\n{added}")
            };
            made.record.insert("notes".to_owned(), json!(notes));
        }
        Ok(())
    }

    /// The `regression` label, which alone decides the tier, follows a tier the edit sets, or clears with no labels.
    fn mark_regression(&self, made: &mut Made) {
        if !self.changes.contains_key("tier") {
            return;
        }
        let marked = text_of(&self.changes, "tier") == tier_name::REGRESSION;
        let mut labels = items(&made.record, "labels").to_vec();
        let held = labels.iter().any(|label| label == tier_name::REGRESSION);
        if marked && !held {
            labels.push(json!(tier_name::REGRESSION));
        } else if !marked && held && !self.changes.contains_key("labels") {
            labels.retain(|label| label != tier_name::REGRESSION);
        } else {
            return;
        }
        made.record.insert("labels".to_owned(), Value::from(labels));
    }

    /// The Start Criteria the edit leaves: what it writes, then what it answers or withdraws.
    fn set_start_criteria(
        &self,
        record: &Map<String, Value>,
        held: &Held,
        allowed: &Allowed,
        made: &mut Made,
    ) -> Result<(), String> {
        let before = items(record, "startCriteria").to_vec();
        // a task holds a stuck mark or an ask, never both
        let mark = self.changes.get("stuck").filter(|mark| truthy(mark));
        let ask = mark
            .and_then(|mark| mark.get("ask"))
            .or_else(|| self.changes.get("ask"))
            .filter(|ask| truthy(ask));
        if self.changes.contains_key("ask") || self.changes.contains_key("stuck") {
            for field in ["ask", "stuck"] {
                let value = self.changes.get(field).filter(|value| truthy(value));
                made.record
                    .insert(field.to_owned(), value.cloned().unwrap_or(Value::Null));
            }
        }
        let stops = self.stops(record, &before);
        let listed = self
            .changes
            .get("startCriteria")
            .and_then(Value::as_array)
            .map(Vec::as_slice);
        // a rewritten description restates the stop criteria; the waits and pushbacks the same edit sends stay beside them
        let restated = stops.filter(|stops| !stops.is_empty()).map(|stops| {
            let kept = listed.into_iter().flatten();
            let kept = kept.filter(|each| {
                each["kind"] == criteria_kind::PUSHBACK || each["gate"] != gate::STOP
            });
            stops.iter().chain(kept).cloned().collect::<Vec<_>>()
        });
        let entries = restated.as_deref().or(listed);
        let sent = entries.is_some() || ask.is_some();
        let mut stored = if sent {
            criteria::written(&before, entries, ask, now())?
        } else {
            before.clone()
        };
        stored.retain(|each| {
            !self
                .drop_waits
                .iter()
                .chain(&allowed.drop_waits)
                .any(|kind| each["kind"] == *kind.as_str())
        });
        let gated: Vec<&str> = waits(&before).map(|each| text(each, "id")).collect();
        let was_waiting =
            !held.state.is_empty() && Some(&held.state) == self.board.waiting.as_ref();
        let target = self.target();
        let leaves = |lane: &String| was_waiting && Some(lane) != self.board.waiting.as_ref();
        let waiting = was_waiting && !target.as_ref().is_some_and(leaves);
        // a wait on a task ends with its question moot: the holder reads the recorded answer
        if !self.moves
            && !self.changes.contains_key("ask")
            && target
                .as_ref()
                .is_some_and(|lane| leaves(lane) && Some(lane) != self.board.attention.as_ref())
        {
            for field in ["ask", "stuck"] {
                made.record.insert(field.to_owned(), Value::Null);
            }
        }
        // the dependencies this edit sends replace the record's, which still holds the old ones here
        let ungated = waits(&stored).next().is_none()
            && self.changes.get("dependencies").map_or_else(
                || items(&made.record, "dependencies").is_empty(),
                |sent| !truthy(sent),
            );
        if waiting && sent && !gated.is_empty() && ungated && self.answer.is_none() {
            let mut gated = gated;
            gated.sort_unstable();
            return Err(format!(
                "a Waiting task keeps its Start Criteria; the edit drops {}",
                gated.join(", ")
            ));
        }
        // a follow-up ask replaced the paragraph this edit's answer answers, so the new one stays unmet
        if let Some(answer) = self.answer.as_ref().or(allowed.answer.as_ref())
            && asks(&stored).eq(asks(&before))
        {
            stored = criteria::meet_answer(&stored, answer, harness_of(&self.by))?;
        }
        if self.withdraw_ask {
            stored = criteria::withdrawn(&stored);
        }
        if self.clear_stops || stops.is_some_and(<[Value]>::is_empty) {
            stored = criteria::cleared_stops(&stored);
        }
        if stored != before {
            made.record
                .insert("startCriteria".to_owned(), Value::from(stored));
        }
        Ok(())
    }

    /// The stop criteria the request reads from a description it rewrites, none when they are the ones `before` holds.
    fn stops(&self, record: &Map<String, Value>, before: &[Value]) -> Option<&[Value]> {
        let stops = self.request.as_ref()?.stops.as_deref()?;
        let described = self.changes.get("description")?;
        let held = before
            .iter()
            .filter(|each| each["gate"] == gate::STOP && each["kind"] != criteria_kind::PUSHBACK);
        (!same(record.get("description"), described) && !held.eq(stops)).then_some(stops)
    }

    /// Whether the edit takes the task out of Done into an open lane.
    fn reopened(&self, held: &Held) -> bool {
        let lane = self.target();
        self.board.done.as_ref() == Some(&held.state)
            && lane.is_some()
            && lane != self.board.done
            && lane != self.board.final_lane
    }

    /// The checklist of `kind` the edit sends over the `old` one, none when it sends none. No edit writes a Definition of
    /// Done: what it sends as one joins the criteria.
    fn checklist_sent(&self, kind: &str, old: &[Value]) -> Result<Option<Vec<Value>>, String> {
        if kind != "ac" {
            return Ok(None);
        }
        let named = |field: &str| self.changes.get(field).and_then(Value::as_array);
        let sent = named("acceptanceCriteria");
        let Some(done) = named("definitionOfDone") else {
            return Ok(sent.cloned());
        };
        let base = sent.map_or(old, Vec::as_slice);
        let grown = with_done(base, done)?;
        Ok((sent.is_some() || grown.len() > base.len()).then_some(grown))
    }

    /// The criteria the edit leaves, numbered, and the events that take the held ones to them.
    fn set_checklists(
        &self,
        held: &Held,
        met_by: &Map<String, Value>,
        made: &mut Made,
    ) -> Result<(), String> {
        let (mut events, mut saved, mut relist) = (Vec::new(), Vec::new(), false);
        let mut listed = false;
        for (kind, field, heading) in CHECKLISTS {
            let old: Vec<Value> = held
                .criteria
                .iter()
                .filter(|held| held["kind"] == kind)
                .cloned()
                .collect();
            let reopened = kind == "ac" && self.reopened(held);
            let met = kind == "ac" && !met_by.is_empty();
            // a list a request sends back as it stands is no change to it
            let changes = |sent: &&Vec<Value>| {
                self.request.is_none()
                    || met
                    || reopened
                    || !request::unchanged(&old, &rows_of(kind, sent, &old).0)
            };
            let written = self.checklist_sent(kind, &old)?;
            let sent = match written.as_ref().filter(changes) {
                Some(sent) => sent,
                None if met || reopened => &old,
                None => {
                    saved.extend(old.iter().map(|held| (held.clone(), held["n"].as_i64())));
                    continue;
                }
            };
            listed = true;
            let number = |item: &Value| item["n"].as_i64();
            if let Some(unknown) = sent
                .iter()
                .filter_map(number)
                .find(|n| !old.iter().any(|held| number(held) == Some(*n)))
            {
                let numbers = number_list(old.iter().filter_map(number));
                return Err(format!(
                    "{} has no {heading} item #{unknown}: it has {numbers}",
                    self.task
                ));
            }
            let (mut new, given) = rows_of(kind, sent, &old);
            if kind == "ac" {
                Self::evidence(met_by, &old, &mut new, &given);
            }
            made.lists.push(field);
            // not among the record's comments, so no rule reads it as the reopen's reason
            if reopened && let Some(cleared) = opened(&mut new) {
                made.events
                    .push(("CommentAdded".to_owned(), json!({ "text": cleared })));
                made.comments.push(cleared);
            }
            // an added criterion's event names no proof, so one with a proof relists
            let grown = new.len() >= old.len()
                && new
                    .iter()
                    .skip(old.len())
                    .all(|item| proof_of(item).is_empty())
                && old.iter().zip(&new).all(|(a, b)| {
                    a["n"] == b["n"] && a["text"] == b["text"] && proof_of(a) == proof_of(b)
                });
            let contiguous = (1_i64..)
                .zip(&new)
                .all(|(n, item)| item["n"].as_i64() == Some(n));
            relist |= !(grown && contiguous);
            if grown {
                for (was, item) in old.iter().zip(&new) {
                    let reworded = truthy(&item["evidence"]) && was["evidence"] != item["evidence"];
                    if was["checked"] != item["checked"] || reworded {
                        let mut payload =
                            json!({ "kind": kind, "n": item["n"], "checked": item["checked"] });
                        if truthy(&item["evidence"]) {
                            payload["evidence"] = item["evidence"].clone();
                        }
                        events.push(("CriterionChecked".to_owned(), payload));
                    }
                }
                for item in new.iter().skip(old.len()) {
                    let payload = json!({ "kind": kind, "text": item["text"] });
                    events.push(("CriterionAdded".to_owned(), payload));
                    if item["checked"] == true {
                        let payload = json!({ "kind": kind, "n": item["n"], "checked": true });
                        events.push(("CriterionChecked".to_owned(), payload));
                    }
                }
            }
            let numbers = continued(&old, &new, &given);
            if field == "acceptanceCriteria" {
                made.record
                    .insert(field.to_owned(), Value::from(new.clone()));
                self.pushed_back(held, &old, &new, &made.record)?;
            }
            saved.extend(new.into_iter().zip(numbers));
        }
        if !listed {
            return Ok(());
        }
        if relist {
            let rows: Vec<Value> = saved
                .into_iter()
                .map(|(mut item, was)| {
                    item["was"] = json!(was);
                    item
                })
                .collect();
            let changes = json!({ "changes": { "criteria": rows } });
            made.events.push(("FieldsEdited".to_owned(), changes));
            made.criteria = Some(rows);
        } else if !events.is_empty() {
            made.criteria = Some(
                saved
                    .into_iter()
                    .map(|(mut item, _)| {
                        let unchanged = held.criteria.iter().find(|was| {
                            was["kind"] == item["kind"]
                                && was["n"] == item["n"]
                                && was["checked"] == item["checked"]
                        });
                        // a criterion checked again keeps what this write says met it
                        let met =
                            item["kind"] == "ac" && met_by.contains_key(&item["n"].to_string());
                        if let Some(was) = unchanged.filter(|_| !met) {
                            item["evidence"] = was["evidence"].clone();
                        }
                        item
                    })
                    .collect(),
            );
            made.events.extend(events);
        }
        Ok(())
    }

    /// What met or struck an Acceptance Criterion stays with it while it is resolved and reads and is proven as before,
    /// and `met` checks each it numbers, but for a struck one, holding what met or struck it.
    fn evidence(met_by: &Map<String, Value>, old: &[Value], new: &mut [Value], given: &[i64]) {
        for item in new {
            let Some(n) = item["n"].as_i64() else {
                continue;
            };
            let was = old.iter().find(|was| was["n"] == n && !given.contains(&n));
            let struck = struck(item);
            if let Some(was) = was
                && (struck || item["checked"] == true)
                && item["text"] == was["text"]
                && proof_of(item) == proof_of(was)
            {
                item["evidence"] = was["evidence"].clone();
            }
            if let Some(met) = met_by.get(&n.to_string()) {
                if !struck {
                    item["checked"] = json!(true);
                }
                item["evidence"] = json!(to_text(met));
            }
        }
    }

    /// Refuse a criterion a session adds to a Review task without declaring it a pushback.
    fn pushed_back(
        &self,
        held: &Held,
        old: &[Value],
        new: &[Value],
        after: &Map<String, Value>,
    ) -> Result<(), String> {
        if Some(&held.state) != self.review.as_ref()
            || self.actor == OPERATOR
            || self.actor.starts_with("starpulse/")
        {
            return Ok(());
        }
        let pushbacks = |entries: &[Value]| {
            entries
                .iter()
                .filter(|each| each["kind"] == criteria_kind::PUSHBACK)
                .count()
        };
        let declared = pushbacks(items(after, "startCriteria"));
        let added = new
            .iter()
            .filter(|item| !old.iter().any(|was| was["text"] == item["text"]))
            .count();
        if added > declared.saturating_sub(self.declared(after)) {
            return Err(
                "a criterion added to a Review task is a pushback: declare each in startCriteria as {\"id\", \"kind\": \
                 \"pushback\", \"subject\": <what resolves it>, \"needsCommit\": <bool>}"
                    .to_owned(),
            );
        }
        Ok(())
    }

    /// How many of the pushbacks `after` holds the task held before this edit: the ones the edit does not send anew.
    fn declared(&self, after: &Map<String, Value>) -> usize {
        let sent = items(&self.changes, "startCriteria");
        items(after, "startCriteria")
            .iter()
            .filter(|each| each["kind"] == criteria_kind::PUSHBACK)
            .filter(|each| !sent.iter().any(|new| new["id"] == each["id"]))
            .count()
    }

    fn set_comments(
        &self,
        record: &Map<String, Value>,
        note: Option<&String>,
        made: &mut Made,
    ) -> Result<(), String> {
        let mut held: Vec<String> = items(record, "comments")
            .iter()
            .filter_map(|held| held.as_str().map(str::to_owned))
            .collect();
        // a park note stays the last comment, which is the one marked as it
        let last = self.comments.len() - usize::from(self.noted && !self.comments.is_empty());
        let (before, parked) = self.comments.split_at(last);
        for comment in before.iter().chain(note).chain(parked) {
            if self.archived.is_none() && !self.reopens && comment.chars().count() > COMMENT_CAP {
                return Err(format!(
                    "a comment holds at most {COMMENT_CAP} characters: write the detail to a file and link its path in the comment"
                ));
            }
            let stripped = strip(comment);
            if stripped.is_empty() || recorded(comment, &held) {
                continue;
            }
            held.push(stripped.to_owned());
            if self.archived.is_some() && stripped == ARCHIVED_PREFIX {
                continue;
            }
            made.comments.push(stripped.to_owned());
            made.events
                .push(("CommentAdded".to_owned(), json!({ "text": stripped })));
        }
        made.record.insert("comments".to_owned(), json!(held));
        Ok(())
    }

    fn set_assignee(&self, held: &Held, made: &mut Made) {
        let Some(assignee) = self.changes.get("assignee").and_then(Value::as_str) else {
            return;
        };
        if assignee == held.assignee {
            return;
        }
        made.record.insert("assignee".to_owned(), json!(assignee));
        made.events.push(if assignee.is_empty() {
            ("Released".to_owned(), json!({}))
        } else {
            ("Claimed".to_owned(), json!({ "assignee": assignee }))
        });
    }

    /// Record the claim or release `made` carries on the task's session rows.
    fn hold_row(db: &Transaction, held: &Held, made: &Made) -> Result<(), Stop> {
        let claim = made
            .events
            .iter()
            .find(|(kind, _)| kind == "Claimed" || kind == "Released");
        let Some((_, payload)) = claim else {
            return Ok(());
        };
        let session = payload["assignee"].as_str().unwrap_or_default();
        match hold(db, &held.uuid, session)? {
            Some(other) => Err(refused(format!(
                "{session} is bound to {other}: a session takes no second task"
            ))),
            None => Ok(()),
        }
    }

    /// Save what `made` changes, and give the version the row reaches and whether a move declared its state.
    fn save(&self, db: &Transaction, held: &Held, made: &Made) -> Result<(i64, bool), Stop> {
        let count = i64::try_from(made.events.len()).unwrap_or(0);
        if count == 0 {
            return Ok((held.version, false));
        }
        let time = now();
        let at = stored(db, time)?;
        let version = held.version + count;
        let before = state_changes::standing(db, &held.uuid)?;
        let mut columns: Vec<(&str, Sql)> = vec![
            ("version", Sql::Integer(version)),
            ("seq", Sql::Integer(newest(db)? + count)),
            ("updated_on", Sql::Text(at.clone())),
            ("updated_by", Sql::Text(self.by.clone())),
        ];
        for (name, value) in made.fields.iter().chain(&made.columns) {
            match name.as_str() {
                name if DEPENDENCY_ROWS.iter().any(|(_, column)| *column == name) => {}
                name if relations::kind_of(name).is_some() => {
                    let kind = relations::kind_of(name).unwrap_or_default();
                    relations::relate(db, &held.uuid, kind, value.as_str())?;
                }
                "milestone" => {
                    let id = milestone_id(db, value.as_str().unwrap_or_default())?;
                    columns.push(("milestone_id", id.map_or(Sql::Null, Sql::Text)));
                }
                name if DOCUMENTS.contains(&name) => {
                    let row = if made.fields.contains_key(name) {
                        &made.fields
                    } else {
                        &made.columns
                    };
                    columns.push((name, Sql::Text(document(row, name))));
                }
                "risks" | "lens_notes" => columns.push((name, Sql::Text(to_text(value)))),
                name => columns.push((
                    name,
                    match value {
                        Value::Null => Sql::Null,
                        Value::String(text) => Sql::Text(text.clone()),
                        other => other.as_i64().map_or(Sql::Null, Sql::Integer),
                    },
                )),
            }
        }
        if self.archived == Some(true) {
            columns.push(("archived_on", Sql::Text(at.clone())));
        }
        // a restore into another lane passes through the one it left, and each lane it leaves keeps its stay
        let mut stands = held.clone();
        let mut declared = false;
        for (lane, status) in made.returned.iter().chain(&made.moved) {
            declared |= Self::leave_lane(
                &self.board,
                db,
                &mut stands,
                (lane, status),
                (time, &at),
                &mut columns,
            )?;
        }
        Self::pinned(db, held, made, time, version, &mut columns)?;
        Self::hold_row(db, held, made)?;
        update_row(db, &held.uuid, columns)?;
        Self::save_children(db, held, made)?;
        if let Some(criteria) = made.fields.get("start_criteria") {
            save_entry_waits(db, &held.uuid, criteria)?;
        }
        for comment in &made.comments {
            let park = made.events.iter().any(|(kind, payload)| {
                kind == "CommentAdded" && payload["parkNote"] == true && payload["text"] == *comment
            });
            add_comment(db, &held.uuid, (&at, &self.actor, &self.by, comment), park)?;
        }
        mark_done(db, &held.uuid)?;
        let kinds: Vec<&str> = made.events.iter().map(|(kind, _)| kind.as_str()).collect();
        let by = (self.actor.as_str(), self.by.as_str());
        state_changes::record(db, &held.uuid, before.as_ref(), by, &kinds)?;
        let mut names: Vec<String> = made
            .events
            .iter()
            .flat_map(|(kind, payload)| match payload["changes"].as_object() {
                Some(changes) if kind == "FieldsEdited" && !changes.is_empty() => {
                    changes.keys().cloned().collect()
                }
                _ => vec![kind.clone()],
            })
            .collect();
        names.sort();
        names.dedup();
        let events = (held.version + 1..).zip(&made.events);
        let events = events.map(|(at, (kind, payload))| (at, kind.as_str(), payload.clone()));
        raise(
            db,
            (&self.depth, &self.actor),
            (&self.task, &held.uuid),
            &names,
            events.collect(),
        )?;
        Ok((version, declared))
    }

    /// The columns leaving `held`'s lane for `lane` sets, over the ones the edit itself set; `held` then stands there.
    fn leave_lane(
        board: &Config,
        db: &Connection,
        held: &mut Held,
        (lane, status): (&str, &str),
        (time, at): (f64, &str),
        columns: &mut Vec<(&str, Sql)>,
    ) -> Result<bool, Stop> {
        let was = Some(&held.state);
        let left_done = was == board.done.as_ref() || was == board.final_lane.as_ref();
        let entered = entering(db, &held.uuid, (lane, status), left_done, at)?;
        if entered.state_id == held.state_id {
            return Ok(entered.declared); // the lane held, spelled otherwise: as the fold reads it, no move
        }
        columns.extend(entered.columns);
        let previous = held.state_id.clone().map_or(Sql::Null, Sql::Text);
        columns.push(("previous_id", previous));
        if !held.state.is_empty() {
            let stay = held
                .state_times
                .get(&held.state)
                .cloned()
                .unwrap_or(Value::Null);
            let seconds = stay["seconds"].as_f64().unwrap_or_default() + (time - held.entered);
            let stays = stay["stays"].as_i64().unwrap_or_default() + 1;
            let seconds = (seconds * 1e6).round_ties_even() / 1e6;
            held.state_times.insert(
                held.state.clone(),
                json!({ "seconds": seconds, "stays": stays }),
            );
            let times = Value::from(held.state_times.clone());
            columns.push(("state_times", Sql::Text(to_text(&times))));
        }
        if board.done.as_deref() == Some(lane) {
            columns.push(("seed", Sql::Text(to_text(&Value::Null))));
        }
        // its question is answered or moot; a park on a board fix keeps it in Waiting, to be asked again
        let parked = board.waiting.as_deref() == Some(lane);
        if board.attention.as_ref() == Some(&held.state) && !parked {
            columns.push(("ask", Sql::Text(to_text(&Value::Null))));
            columns.push(("stuck", Sql::Text(to_text(&Value::Null))));
        }
        lane.clone_into(&mut held.state);
        status.clone_into(&mut held.label);
        held.state_id = entered.state_id;
        held.entered = time;
        Ok(entered.declared)
    }

    /// The columns the claim and request events set over what the row holds.
    fn pinned(
        db: &Connection,
        held: &Held,
        made: &Made,
        time: f64,
        version: i64,
        columns: &mut Vec<(&str, Sql)>,
    ) -> rusqlite::Result<()> {
        let document = |name: &str| -> rusqlite::Result<Value> {
            let text: Option<String> = db.query_row(
                &format!("SELECT \"{name}\" FROM tasks WHERE id = ?1"),
                [&held.uuid],
                |row| row.get(0),
            )?;
            Ok(text
                .and_then(|text| serde_json::from_str(&text).ok())
                .unwrap_or(Value::Null))
        };
        let first = version - i64::try_from(made.events.len()).unwrap_or(0) + 1;
        for (at, (kind, payload)) in (first..).zip(&made.events) {
            match kind.as_str() {
                "Claimed" => {
                    let mut pins = document("pins")?.as_array().cloned().unwrap_or_default();
                    let session = &payload["assignee"];
                    if pins.iter().all(|pin| pin["session"] != *session) {
                        pins.push(json!({ "session": session, "pinned_at": time }));
                        columns.push(("pins", Sql::Text(to_text(&Value::from(pins)))));
                    }
                }
                "LaneRequested" => {
                    let mut request = payload.clone();
                    if let Some(lane) = payload["lane"].as_str() {
                        request["lane"] = json!(spelling_of(db, lane)?);
                    }
                    request["version"] = json!(at);
                    request["at"] = json!(time);
                    columns.push(("lane_request", Sql::Text(to_text(&request))));
                }
                "LaneRequestSettled"
                    if document("lane_request")?["version"] == payload["request"] =>
                {
                    columns.push(("lane_request", Sql::Text(to_text(&Value::Null))));
                }
                _ => {}
            }
        }
        Ok(())
    }

    /// Restate the criteria and dependency rows when the edit changes either.
    fn save_children(db: &Transaction, held: &Held, made: &Made) -> Result<(), Stop> {
        let relisted = DEPENDENCY_ROWS
            .iter()
            .any(|(_, column)| made.fields.contains_key(*column));
        if made.criteria.is_none() && !relisted {
            return Ok(());
        }
        let listed = |field: &str| -> Vec<String> {
            items(&made.record, field)
                .iter()
                .filter_map(|entry| entry.as_str().map(str::to_owned))
                .collect()
        };
        let marks: Map<String, Value> = made
            .record
            .get("dependencyKinds")
            .and_then(Value::as_object)
            .into_iter()
            .flatten()
            .map(|(key, mark)| (key.to_lowercase(), mark.clone()))
            .collect();
        let criteria = made.criteria.as_ref().unwrap_or(&held.criteria);
        criterion_rows::save_criteria(db, &held.uuid, criteria)?;
        child_rows(
            db,
            &held.uuid,
            (&listed("dependencies"), &listed("dependencyNeeds")),
            &marks,
            true,
        )?;
        Ok(())
    }
}

fn text_of<'a>(record: &'a Map<String, Value>, field: &str) -> &'a str {
    record
        .get(field)
        .and_then(Value::as_str)
        .unwrap_or_default()
}

/// The entries that gate a Waiting task and are not met.
fn waits(entries: &[Value]) -> impl Iterator<Item = &Value> {
    entries.iter().filter(|each| {
        (each["kind"] == criteria_kind::EVENT || each["kind"] == criteria_kind::MILESTONE)
            && !truthy(&each["met"])
    })
}

/// The asks the `operator_answer` criteria hold, answered or not.
pub(crate) fn asks(entries: &[Value]) -> impl Iterator<Item = &Value> {
    entries
        .iter()
        .filter(|each| each["kind"] == criteria_kind::OPERATOR_ANSWER)
        .map(|each| &each["ask"])
}

/// Whether the task's `comments` already record `text`.
fn recorded(text: &str, comments: &[String]) -> bool {
    if text.starts_with(MERGE_EVIDENCE) {
        return comments.iter().any(|held| held == strip(text));
    }
    let Some(prefix) = REPEATED.iter().find(|prefix| text.starts_with(*prefix)) else {
        return false;
    };
    let latest = comments.iter().rev().find(|held| held.starts_with(prefix));
    latest.is_some_and(|held| held == strip(text))
}

fn held(db: &Connection, uuid: String) -> rusqlite::Result<Held> {
    let mut held = db
        .prepare_cached(&format!(
            "SELECT (SELECT s.key FROM machine_states s WHERE s.id = t.state_id), {CLAIMED}, t.plan_revisions, \
             t.state_id, unixepoch(substr(t.entered_on, 1, 19)) + CAST(substr(t.entered_on, 20) AS REAL), \
             t.state_times, t.archived_on IS NOT NULL, \
             (SELECT s.label FROM machine_states s WHERE s.id = t.state_id), \
             (SELECT s.key FROM machine_states s WHERE s.id = t.previous_id), \
             (SELECT s.label FROM machine_states s WHERE s.id = t.previous_id), t.version, {holder} \
             FROM tasks t WHERE t.id = ?1",
            holder = holder_sql()
        ))?
        .query_row([&uuid], |row| {
            Ok(Held {
                uuid: String::new(),
                version: row.get(10)?,
                etag: None,
                state: row.get::<_, Option<String>>(0)?.unwrap_or_default(),
                assignee: row.get::<_, Option<String>>(1)?.unwrap_or_default(),
                holder: row.get(11)?,
                plan_revisions: row.get::<_, Option<i64>>(2)?.unwrap_or_default(),
                criteria: Vec::new(),
                awaits_merge: false,
                state_id: row.get(3)?,
                entered: row.get::<_, Option<f64>>(4)?.unwrap_or_default(),
                state_times: row
                    .get::<_, Option<String>>(5)?
                    .and_then(|text| serde_json::from_str(&text).ok())
                    .unwrap_or_default(),
                archived: row.get(6)?,
                label: row.get::<_, Option<String>>(7)?.unwrap_or_default(),
                previous: row
                    .get::<_, Option<String>>(8)?
                    .zip(row.get::<_, Option<String>>(9)?),
            })
        })?;
    let mut criteria = db.prepare_cached(
        "SELECT kind, n, text, checked, evidence, proof, machine, event FROM task_criteria WHERE task_id = ?1 \
         ORDER BY kind, n",
    )?;
    held.criteria = criteria
        .query_map([&uuid], |row| {
            let mut criterion = proof_of(&json!({
                "proof": row.get::<_, String>(5)?,
                "machine": row.get::<_, String>(6)?,
                "event": row.get::<_, String>(7)?,
            }));
            criterion.extend([
                ("kind".to_owned(), json!(row.get::<_, String>(0)?)),
                ("n".to_owned(), json!(row.get::<_, i64>(1)?)),
                ("text".to_owned(), json!(row.get::<_, String>(2)?)),
                ("checked".to_owned(), json!(row.get::<_, bool>(3)?)),
                (
                    "evidence".to_owned(),
                    json!(row.get::<_, Option<String>>(4)?.unwrap_or_default()),
                ),
            ]);
            Ok(Value::Object(criterion))
        })?
        .collect::<rusqlite::Result<Vec<_>>>()?;
    held.uuid = uuid;
    Ok(held)
}
