//! A stored task's edit, move, criterion check, park or archive: the caller composes its row, from the one it read at `head`, and the
//! writer judges the guard's rules over the store as it stands, then saves the row, its criteria, dependencies and
//! comments, and queues what follows. A task that moved past `head` is refused, for the caller to read again.

use starpulse_engine::time::stored;
use std::cell::RefCell;
use std::collections::HashMap;
use std::rc::Rc;

use rusqlite::types::Value as Sql;
use rusqlite::{Connection, OptionalExtension, Transaction, params_from_iter};
use serde::Deserialize;
use serde_json::{Map, Value, json};

use crate::board::{self, Stored};
use crate::create::{
    DOCUMENTS, NUMBERS, TEXTS, add_comment, child_rows, document, mark_done, newest, raise,
    save_entry_waits, state_of, texts,
};
use crate::event_log::EventLog;
use crate::guard::{Config, Rules, Task};
use crate::loaded::{Cache, loaded};
use crate::refusal::Invalid;
use crate::task_write::now;
use crate::waits::Waits;
use starpulse_engine::Stop;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct SaveTask {
    board: Config,
    /// The task's key, and the row version the caller composed its write over.
    task: String,
    head: i64,
    actor: String,
    /// Who the row names as writer.
    by: String,
    /// The policy actions that led to the write, "" for a person's.
    depth: String,
    /// The task as the caller read it, and as the write leaves it, as the guard's rules judge them; a write no rule
    /// judges (an archive's, a restore's) names no `after`.
    earlier: Option<Judged>,
    after: Option<Judged>,
    typed: Map<String, Value>,
    /// Whether the write is judged under no rules, as a comment alone is; a freeze and the board's types still are.
    #[serde(default)]
    ruleless: bool,
    /// The row the write's events fold to.
    row: Map<String, Value>,
    milestone: String,
    /// The `(type, payload)` of each event the write appends, and the fields it sets.
    events: Vec<(String, Value)>,
    fields: Vec<String>,
    /// The comments the events add, as `{at, actor, text}`, a park note with `park_note`.
    comments: Vec<Map<String, Value>>,
    /// Whether the criteria and dependency rows are saved from the row.
    children: bool,
    moved: Option<Moved>,
    /// Whether the card's phase is restated: the task is, or was, in the working lane.
    phase: bool,
    /// Whether the write archives the task or takes it back, none for one that does neither.
    #[serde(default)]
    archived: Option<bool>,
    /// What the write makes the task wait on, read again over the store as it stands.
    #[serde(default)]
    waits: Waits,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Judged {
    front: Map<String, Value>,
    body: String,
}

/// The lane the write moves the task to; the feed records the move in the lane history once it is answered.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Moved {
    lane: String,
    status: String,
}

pub(crate) fn stale(task: &str, head: i64, stored: Option<i64>) -> Stop {
    let shown = stored.map_or_else(|| "none".to_owned(), |version| version.to_string());
    Stop::Invalid(Invalid::new(
        "stale_version",
        format!("{task} moved from {head} to {shown}"),
    ))
}

/// The warnings of the board's rules on the write that leaves `after` of `earlier`, or why they refuse it.
pub(crate) fn judged(
    db: &Connection,
    cache: &mut Cache,
    (config, ruleless): (&Config, bool),
    (earlier, after): (Option<&Task>, Task),
    (typed, actor): (&Map<String, Value>, &str),
) -> Result<Vec<String>, Stop> {
    let rules = if ruleless {
        Rc::new(Rules::load(&[]).map_err(Stop::Malformed)?)
    } else {
        loaded(db, cache)?.map_err(Stop::Malformed)?
    };
    let conflicts = HashMap::new();
    let board = Stored {
        db,
        config,
        conflicts: &conflicts,
        failed: RefCell::new(None),
    };
    let judged = rules.judge(config, &board, earlier, after, typed, actor);
    if let Some(error) = board.failed.into_inner() {
        return Err(error.into());
    }
    let (verdict, _) = judged.map_err(Stop::Malformed)?;
    if !verdict.ok {
        let mut invalid = Invalid::new("rule_refused", verdict.message);
        invalid.skill = verdict.skill.into();
        invalid.rule = verdict.rule.into();
        return Err(invalid.into());
    }
    Ok(verdict.warnings)
}

/// The id of the milestone `key` names.
pub(crate) fn milestone_id(db: &Connection, key: &str) -> rusqlite::Result<Option<String>> {
    db.prepare_cached("SELECT id FROM milestones WHERE \"key\" = ?1")?
        .query_row([key], |found| found.get(0))
        .optional()
}

/// What a move sets on the row, the role of the lane entered, and whether the move declared that lane's state.
pub(crate) struct Entering {
    pub columns: Vec<(&'static str, Sql)>,
    pub state_id: Option<String>,
    pub role: Option<String>,
    pub declared: bool,
}

/// The move of the task `uuid` into `lane`, spelled `status`, at `at`.
pub(crate) fn entering(
    db: &Connection,
    uuid: &str,
    (lane, status): (&str, &str),
    at: &str,
) -> Result<Entering, Stop> {
    let text = |value: Option<String>| value.map_or(Sql::Null, Sql::Text);
    let (state, declared) = state_of(db, lane, status)?;
    let role = state_role(db, state.as_deref())?;
    // a move into Done keeps the time the task was first done, and an archive from there stays complete
    let completed: Option<String> = db.query_row(
        "SELECT completed_on FROM tasks WHERE id = ?1",
        [uuid],
        |found| found.get(0),
    )?;
    let completed = match role.as_deref() {
        Some("done") => completed.or_else(|| Some(at.to_owned())),
        Some("final") => completed,
        _ => None,
    };
    let columns = vec![
        ("state_id", text(state.clone())),
        ("entered_on", Sql::Text(at.to_owned())),
        ("completed_on", text(completed)),
    ];
    Ok(Entering {
        columns,
        state_id: state,
        role,
        declared,
    })
}

/// The role the board state of `id` plays, none for a state with none.
pub(crate) fn state_role(db: &Connection, id: Option<&str>) -> rusqlite::Result<Option<String>> {
    Ok(db
        .query_row(
            "SELECT role FROM machine_states WHERE id = ?1",
            [id],
            |found| found.get(0),
        )
        .optional()?
        .flatten())
}

/// Set `columns` on the row of the task `uuid`.
pub(crate) fn update_row(
    db: &Connection,
    uuid: &str,
    columns: Vec<(&str, Sql)>,
) -> rusqlite::Result<()> {
    let set: Vec<String> = columns
        .iter()
        .enumerate()
        .map(|(at, (name, _))| format!("\"{name}\" = ?{}", at + 2))
        .collect();
    let values = std::iter::once(Sql::Text(uuid.to_owned()))
        .chain(columns.into_iter().map(|(_, value)| value));
    db.execute(
        &format!("UPDATE tasks SET {} WHERE id = ?1", set.join(", ")),
        params_from_iter(values),
    )?;
    Ok(())
}

impl SaveTask {
    /// Save the write, answering `{version, warnings, declared}` (whether a move declared a state), or `{refused, ...}`
    /// for a wait the store refuses.
    pub fn apply(
        &self,
        transaction: &Transaction,
        log: &mut dyn EventLog,
        cache: &mut Cache,
    ) -> Result<Value, Stop> {
        let held = board::version(transaction, &self.task)?;
        if held != Some(self.head) {
            return Err(stale(&self.task, self.head, held));
        }
        let uuid = board::found(transaction, &self.task)?
            .ok_or_else(|| Stop::Malformed(format!("{} is not on the board", self.task)))?;
        if let Some(refusal) = self.waits.refusal(transaction, &self.task)? {
            return Ok(refusal);
        }
        let warnings = match &self.after {
            Some(after) => {
                let task = |judged: &Judged| Task {
                    front: judged.front.clone(),
                    body: judged.body.clone(),
                };
                let earlier = self.earlier.as_ref().map(task);
                judged(
                    transaction,
                    cache,
                    (&self.board, self.ruleless),
                    (earlier.as_ref(), task(after)),
                    (&self.typed, &self.actor),
                )?
            }
            None => Vec::new(),
        };
        let at = stored(transaction, now())?;
        let version = self.head + i64::try_from(self.events.len()).unwrap_or(0);
        let declared = self.update(transaction, &uuid, &at, version)?;
        if self.children {
            self.save_children(transaction, &uuid)?;
        }
        self.add_comments(transaction, &uuid)?;
        mark_done(transaction, &uuid)?;
        if !self.events.is_empty() {
            let events = (self.head + 1..).zip(&self.events);
            let events = events.map(|(at, (kind, payload))| (at, kind.as_str(), payload.clone()));
            raise(
                transaction,
                (&self.depth, &self.actor),
                (&self.task, &uuid),
                &self.fields,
                events.collect(),
            )?;
        }
        if self.phase {
            log.restate_phase(transaction, &self.task)?;
        }
        Ok(json!({ "version": version, "warnings": warnings, "declared": declared }))
    }

    fn update(&self, db: &Transaction, uuid: &str, at: &str, version: i64) -> Result<bool, Stop> {
        let text =
            |value: Option<&str>| value.map_or(Sql::Null, |value| Sql::Text(value.to_owned()));
        let milestone = milestone_id(db, &self.milestone)?;
        let mut columns: Vec<(&str, Sql)> = vec![
            ("version", Sql::Integer(version)),
            ("seq", Sql::Integer(newest(db)? + (version - self.head))),
            ("updated_on", Sql::Text(at.to_owned())),
            ("updated_by", Sql::Text(self.by.clone())),
            ("milestone_id", text(milestone.as_deref())),
        ];
        if let Some(archived) = self.archived {
            columns.push(("archived_on", text(archived.then_some(at))));
        }
        let mut declared = false;
        if let Some(moved) = &self.moved {
            let entered = entering(db, uuid, (&moved.lane, &moved.status), at)?;
            declared = entered.declared;
            columns.extend(entered.columns);
            let previous = self.row.get("previous_id").and_then(Value::as_str);
            columns.push(("previous_id", text(previous)));
        }
        for name in TEXTS {
            columns.push((name, text(self.row.get(name).and_then(Value::as_str))));
        }
        for name in NUMBERS {
            let held = self.row.get(name).and_then(Value::as_i64);
            columns.push((name, held.map_or(Sql::Null, Sql::Integer)));
        }
        for name in DOCUMENTS {
            columns.push((name, Sql::Text(document(&self.row, name))));
        }
        update_row(db, uuid, columns)?;
        Ok(declared)
    }

    /// Make the task's criteria and wait rows the ones its row lists.
    fn save_children(&self, db: &Transaction, uuid: &str) -> Result<(), Stop> {
        let listed = |name: &str| self.row.get(name).and_then(Value::as_array);
        let marks = self.row.get("dependency_kinds").and_then(Value::as_object);
        child_rows(
            db,
            uuid,
            listed("criteria").map_or(&[], Vec::as_slice),
            (
                &texts(&self.row, "dependencies"),
                &texts(&self.row, "dependency_needs"),
            ),
            marks.unwrap_or(&Map::new()),
        )?;
        let criteria = self.row.get("start_criteria").unwrap_or(&Value::Null);
        save_entry_waits(db, uuid, criteria)?;
        Ok(())
    }

    fn add_comments(&self, db: &Transaction, uuid: &str) -> Result<(), Stop> {
        for note in &self.comments {
            let text = |name: &str| note[name].as_str().unwrap_or_default();
            let park_note = note.get("park_note").is_some_and(|mark| mark == true);
            add_comment(
                db,
                uuid,
                (text("at"), text("actor"), text("text")),
                park_note,
            )?;
        }
        Ok(())
    }
}
