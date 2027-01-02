//! Task creates: the checks a new task must pass, its guard rules and the rows, events and lane entry it leaves. The
//! caller composes the row; each task of a write lands in a savepoint of its own, so a refused one leaves the others.
//! The writer files them on its transaction, and a Python caller with no writer on its own connection.

use std::cell::RefCell;
use std::collections::{HashMap, HashSet, VecDeque};

use rusqlite::{Connection, OptionalExtension, Transaction};
use serde::Deserialize;
use serde_json::{Map, Value, json};
use starpulse_contracts::task_values::criteria_kind;
use uuid::Uuid;

use crate::board::{self, Stored};
use crate::criterion_rows;
use crate::event_log::{EventLog, FilingLog};
use crate::guard::{Config, Rules, Task, Verdict};
use crate::listed::{self, Parent};
use crate::loaded::{Cache, loaded};
use crate::refusal::{Invalid, truthy};
use crate::relations;
use crate::save::{place, same_profile};
use crate::task_write::{TaskWrite, now};
use starpulse_engine::holder::HELD_ELSEWHERE;
use starpulse_engine::outbox::queue;
use starpulse_engine::state_changes;
use starpulse_engine::time::stored;
use starpulse_engine::values::session_state::WORKING;
use starpulse_engine::{Stop, Store, Value as Sql, bound, declare_state, machine_id, to_text};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct CreateTasks {
    board: Config,
    /// The task keys' prefix, `<prefix>-N`.
    prefix: String,
    /// Whether a task created among two or more must name a milestone.
    cohort_milestone: bool,
    /// The oldest filing a create sent again answers, epoch seconds.
    since: f64,
    /// The revision of the validation profile the tasks' kind, type and description were checked at.
    profile_revision: i64,
    /// The lane a session holds one task in, and the lanes a task a new one blocks may be in.
    working: Option<String>,
    blockable: Vec<String>,
    tasks: Vec<NewTask>,
    /// Whether one refused task keeps every task of this write from being filed.
    #[serde(default)]
    all_or_none: bool,
}

/// One task to file. `row` holds its columns as the caller's fold makes them, `seed` its `TaskCreated` payload, and
/// `front`, `body` and `typed` what the guard rules judge.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct NewTask {
    title: String,
    description: String,
    actor: String,
    /// Who the row and its events name as writer, and as creator when the row names none.
    by: String,
    created_by: String,
    /// The policy actions that led to the write, "" for a person's.
    depth: String,
    /// The session filing it, "" for none: only a session's create is looked up.
    session: String,
    /// The task an earlier send of this create filed: nothing is written.
    filed: Option<String>,
    /// The position of an earlier task of this write under the same request key, whose task answers this one too.
    repeats: Option<usize>,
    /// The positions of the earlier tasks of this write it waits on.
    after: Vec<usize>,
    /// Whether the session claims it, and every assignee name that is that session.
    claim: bool,
    holding: Vec<String>,
    /// The caller refuses the claim for a reason outside the store.
    barred: bool,
    /// Why the caller's details make no task, "" for one that does.
    unfit: String,
    milestone: String,
    dependencies: Vec<String>,
    blocks: Vec<String>,
    status: String,
    lane: String,
    front: Map<String, Value>,
    body: String,
    typed: Map<String, Value>,
    row: Map<String, Value>,
    seed: Map<String, Value>,
    /// The `[actor, session, harness]` its lane move names, none for a board that keeps no lanes.
    who: Option<[String; 3]>,
    /// Whether the lane move logs a `board:lanes` entry.
    logged: bool,
}

/// The guard verdicts read before the batch, over the store as `stamp` left it.
pub struct Judged {
    stamp: i64,
    verdicts: Vec<Option<(String, Verdict, Task)>>,
}

pub(crate) const TEXTS: [&str; 15] = [
    "title",
    "type",
    "priority",
    "kind",
    "model",
    "effort",
    "impact",
    "urgency",
    "tier",
    "source",
    "created_by",
    "description",
    "plan",
    "notes",
    "final_summary",
];
pub(crate) const NUMBERS: [&str; 2] = ["size", "plan_revisions"];
pub(crate) const DOCUMENTS: [&str; 14] = [
    "start_criteria",
    "ask",
    "stuck",
    "frozen",
    "actor_memory",
    "aliases",
    "state_times",
    "pins",
    "lane_request",
    "seed",
    "labels",
    "references",
    "documentation",
    "modified_files",
];

/// The text the `name` column stores of the row, one of `DOCUMENTS`.
pub(crate) fn document(row: &Map<String, Value>, name: &str) -> String {
    let held = row.get(name).unwrap_or(&Value::Null);
    if name == "start_criteria" {
        to_text(&kept(held))
    } else {
        to_text(held)
    }
}

/// The position of the row written last: every task write moves it on.
pub(crate) fn newest(db: &dyn Store) -> rusqlite::Result<i64> {
    db.query_row("SELECT coalesce(max(seq), 0) FROM tasks", bound![], |row| {
        row.get(0)
    })
}

/// The verdict on filing `item` as `key`, waiting also on the tasks `waits` names.
fn verdict(
    db: &dyn Store,
    rules: &Rules,
    config: &Config,
    item: &NewTask,
    key: &str,
    waits: &[String],
) -> Result<(Verdict, Task), Stop> {
    let mut front = item.front.clone();
    front.insert("id".to_owned(), json!(key));
    if !waits.is_empty() {
        front.insert(
            "dependencies".to_owned(),
            json!([item.dependencies.as_slice(), waits].concat()),
        );
    }
    let conflicts = HashMap::new();
    let board = Stored {
        db,
        config,
        conflicts: &conflicts,
        failed: RefCell::new(None),
    };
    let task = Task {
        front,
        body: item.body.clone(),
    };
    let judged = rules.judge(config, &board, None, task, &item.typed, &item.actor);
    if let Some(error) = board.failed.into_inner() {
        return Err(error.into());
    }
    judged.map_err(Stop::Malformed)
}

impl CreateTasks {
    /// Judge each task that waits on no other of this write, under the key it takes if every one before it lands.
    pub fn judge(&self, db: &Connection, cache: &mut Cache) -> Result<Judged, Stop> {
        let stamp = newest(db)?;
        let rules = loaded(db, cache)?.map_err(Stop::Malformed)?;
        let mut number: i64 = db
            .query_row(
                "SELECT last_number FROM task_counters WHERE prefix = lower(?1)",
                [&self.prefix],
                |row| row.get(0),
            )
            .optional()?
            .unwrap_or(0);
        let mut verdicts = Vec::new();
        for item in &self.tasks {
            if item.filed.is_some() || !item.after.is_empty() {
                verdicts.push(None);
                continue;
            }
            number += 1;
            let key = format!("{}-{number}", self.prefix);
            let (judged, task) = verdict(db, &rules, &self.board, item, &key, &[])?;
            verdicts.push(Some((key, judged, task)));
            // only the first can stand: filing it moves the store, refusing it gives its number back
            break;
        }
        Ok(Judged { stamp, verdicts })
    }

    /// `file` under the rules the store's governing policies bind.
    pub fn apply(
        &self,
        transaction: &Transaction,
        log: &mut dyn EventLog,
        cache: &mut Cache,
        judged: Option<Judged>,
    ) -> Result<Value, Stop> {
        let rules = loaded(transaction, cache)?.map_err(Stop::Malformed)?;
        self.file(transaction, log, &rules, judged)
    }

    /// File each task on the caller's `store`, inside its transaction, answering per task `{task, again, unblocked}` or
    /// `{refused, ...}`. With `all_or_none`, a refused one rolls back every task of the write, whatever the others
    /// answer.
    pub fn file<D: Store, L: FilingLog<D> + ?Sized>(
        &self,
        store: &D,
        log: &mut L,
        rules: &Rules,
        judged: Option<Judged>,
    ) -> Result<Value, Stop> {
        let db: &dyn Store = store;
        same_profile(db, self.profile_revision)?;
        let (stamp, mut verdicts) = judged.map_or((None, Vec::new()), |judged| {
            (Some(judged.stamp), judged.verdicts)
        });
        verdicts.resize_with(self.tasks.len(), || None);
        let mut filing = Filing {
            write: self,
            store,
            log,
            rules,
            stamp,
            filed: Vec::new(),
            claimed: HashSet::new(),
            unstored: Vec::new(),
        };
        let mut answers = Vec::new();
        let mut refused = false;
        db.execute("SAVEPOINT cohort", bound![])?;
        for (item, judged) in self.tasks.iter().zip(verdicts) {
            let replayed = filing.replayed(item).is_some();
            if !filing.stands_apart(item) {
                filing.store()?;
            }
            db.execute("SAVEPOINT filing", bound![])?;
            let (key, answer) = match filing.one(item, judged) {
                Ok((key, again)) => {
                    // an earlier send of the same request did its blocks
                    let unblocked = if replayed {
                        Map::new()
                    } else {
                        filing.block(item, &key)?
                    };
                    let answer = json!({ "task": key, "again": again, "unblocked": unblocked });
                    (Some(key), answer)
                }
                Err(Refusal::Refused(answer)) => {
                    db.execute("ROLLBACK TO filing", bound![])?;
                    refused = true;
                    (None, answer)
                }
                Err(Refusal::Stop(stop)) => return Err(stop),
            };
            db.execute("RELEASE filing", bound![])?;
            if let (Some(_), true) = (&key, item.claim && !replayed) {
                filing.claimed.insert(item.session.clone());
            }
            filing.filed.push(key);
            answers.push(answer);
        }
        filing.store()?;
        if self.all_or_none && refused {
            db.execute("ROLLBACK TO cohort", bound![])?;
        }
        db.execute("RELEASE cohort", bound![])?;
        Ok(Value::from(answers))
    }
}

enum Refusal {
    /// What the caller raises for this task alone.
    Refused(Value),
    Stop(Stop),
}

impl From<Stop> for Refusal {
    fn from(stop: Stop) -> Self {
        Self::Stop(stop)
    }
}

impl From<rusqlite::Error> for Refusal {
    fn from(error: rusqlite::Error) -> Self {
        Self::Stop(error.into())
    }
}

fn refused(code: &str, mut detail: Value) -> Refusal {
    detail["refused"] = json!(code);
    Refusal::Refused(detail)
}

/// A row as a create's checks read it.
pub(crate) struct Held {
    pub(crate) key: String,
    lane: Option<String>,
    archived_on: bool,
    archived: bool,
    dependencies: Vec<String>,
    /// Its state is a resting end.
    rests: bool,
}

pub(crate) fn held(db: &dyn Store, name: &str) -> rusqlite::Result<Option<Held>> {
    let Some(id) = board::found(db, name)? else {
        return Ok(None);
    };
    let query = format!(
        "SELECT t.\"key\", s.key, t.archived_on IS NOT NULL, {}, {}, coalesce((SELECT state_id FROM task_lanes WHERE task_id = t.id) IN ({}), 0) \
         FROM tasks t LEFT JOIN machine_states s ON s.id = (SELECT state_id FROM task_lanes WHERE task_id = t.id) WHERE t.id = ?1",
        board::ARCHIVED,
        board::DEPENDENCIES,
        board::RESTING_STATE_IDS
    );
    db.query_row(&query, bound![id], |row| {
        let waits: String = row.get(4)?;
        Ok(Held {
            key: row.get(0)?,
            lane: row.get(1)?,
            archived_on: row.get(2)?,
            archived: row.get(3)?,
            dependencies: serde_json::from_str(&waits).unwrap_or_default(),
            rests: row.get(5)?,
        })
    })
    .optional()
}

/// The row a wait or a block may name, or the code that refuses one on it.
pub(crate) fn open(task: Option<Held>) -> Result<Held, &'static str> {
    match task {
        None => Err("not_on_board"),
        Some(task) if task.rests => Err("already_done"),
        Some(task) if task.archived && task.archived_on => Err("archived"),
        Some(task) if task.archived => Err("not_on_board"),
        Some(task) => Ok(task),
    }
}

/// The names no row answers to, each once.
pub(crate) fn unknown<'a>(
    db: &dyn Store,
    names: &'a [String],
) -> rusqlite::Result<Vec<&'a String>> {
    let mut unknown: Vec<&String> = Vec::new();
    for name in names {
        if !unknown.contains(&name) && board::found(db, name)?.is_none() {
            unknown.push(name);
        }
    }
    Ok(unknown)
}

/// The chain of task keys from `start` through the dependencies each names to `target`.
pub(crate) fn route(
    db: &dyn Store,
    start: &str,
    target: &str,
) -> rusqlite::Result<Option<Vec<String>>> {
    // `start` is a name the caller gave (a key, UUID or alias); the dependencies it leads to are keys
    let start = held(db, start)?.map_or_else(|| start.to_owned(), |task| task.key);
    let mut seen = HashSet::from([start.to_lowercase()]);
    let mut pending = VecDeque::from([vec![start]]);
    while let Some(path) = pending.pop_front() {
        let last = path.last().map(String::as_str).unwrap_or_default();
        if last.to_lowercase() == target.to_lowercase() {
            return Ok(Some(path));
        }
        for name in held(db, last)?
            .map(|task| task.dependencies)
            .unwrap_or_default()
        {
            if seen.insert(name.to_lowercase()) {
                pending.push_back([path.as_slice(), &[name]].concat());
            }
        }
    }
    Ok(None)
}

/// A task judged and keyed, with what its rows hold.
struct Drafted<'a> {
    item: &'a NewTask,
    key: String,
    uuid: String,
    columns: Vec<(&'static str, Sql)>,
    row: Map<String, Value>,
    seed: Map<String, Value>,
    dependencies: Vec<String>,
    now: f64,
}

struct Filing<'a, D: Store, L: FilingLog<D> + ?Sized> {
    write: &'a CreateTasks,
    store: &'a D,
    log: &'a mut L,
    rules: &'a Rules,
    /// `Judged::stamp`: the store the verdicts were read over.
    stamp: Option<i64>,
    /// Per task done so far, its key, none for a refused one.
    filed: Vec<Option<String>>,
    claimed: HashSet<String>,
    /// The tasks filed whose rows wait to be stored together, which costs less than a statement each.
    unstored: Vec<Drafted<'a>>,
}

impl<'a, D: Store, L: FilingLog<D> + ?Sized> Filing<'a, D, L> {
    fn db(&self) -> &dyn Store {
        self.store
    }

    /// The task an earlier send of `item`, in this write or before it, filed: nothing more is done for it.
    fn replayed(&self, item: &NewTask) -> Option<String> {
        let earlier = || item.repeats.and_then(|at| self.filed.get(at)?.clone());
        item.filed.clone().or_else(earlier)
    }

    /// Whether no check of `item` can read a task whose rows wait: each other field that names a task, a session or a
    /// source is empty, it starts no work, and none of those tasks is its twin.
    fn stands_apart(&self, item: &NewTask) -> bool {
        let names = |field: &str| {
            let held = |record: &Map<String, Value>| record.get(field).is_some_and(truthy);
            held(&item.row) || held(&item.front)
        };
        let twin = |other: &Drafted| {
            other.item.title == item.title && other.item.description == item.description
        };
        item.after.is_empty()
            && item.dependencies.is_empty()
            && item.blocks.is_empty()
            && !item.claim
            && Some(&item.lane) != self.write.working.as_ref()
            && !["assignee", "source", "needs_attention"]
                .into_iter()
                .any(names)
            && !self.unstored.iter().any(twin)
    }

    /// The task's key, and whether an earlier create of it is answered instead.
    fn one(
        &mut self,
        item: &'a NewTask,
        judged: Option<(String, Verdict, Task)>,
    ) -> Result<(String, bool), Refusal> {
        if let Some(task) = self.replayed(item) {
            return Ok((task, false));
        }
        if item.claim && self.claimed.contains(&item.session) {
            return Err(refused(
                "session_claimed",
                json!({ "session": item.session }),
            ));
        }
        let mut waits = Vec::new();
        for (at, position) in item.after.iter().enumerate() {
            match self.filed.get(*position) {
                Some(Some(task)) => waits.push(task.clone()),
                _ => {
                    return Err(refused(
                        "refused_position",
                        json!({ "at": at, "position": position }),
                    ));
                }
            }
        }
        if let Some(task) = self.sent_before(item, &waits)? {
            return Ok((task, true));
        }
        self.checked(item, &waits)?;
        Ok((self.file(item, &waits, judged)?, false))
    }

    /// Add the new task `key` to the dependencies of each task `blocks` names, each edit in a savepoint of its own: why
    /// each one the rules refuse was not made, by task.
    fn block(&self, item: &NewTask, key: &str) -> Result<Map<String, Value>, Stop> {
        let db = self.db();
        let mut unblocked = Map::new();
        for (at, name) in item.blocks.iter().enumerate() {
            if item.blocks[..at].contains(name) {
                continue;
            }
            db.execute("SAVEPOINT blocking", bound![])?;
            match self.wait_on(item, name, key) {
                Ok(()) => {}
                Err(Stop::Store(error)) => return Err(error.into()),
                Err(stop) => {
                    db.execute("ROLLBACK TO blocking", bound![])?;
                    let why = match stop {
                        Stop::Invalid(invalid) => invalid.error,
                        Stop::Malformed(reason) => reason,
                        Stop::Store(error) => error.to_string(),
                    };
                    unblocked.insert(name.clone(), json!(why));
                }
            }
            db.execute("RELEASE blocking", bound![])?;
        }
        Ok(unblocked)
    }

    /// Make `name` wait on `key`, as a park on a task does: its question is moot, and the event waits it is past clear.
    /// A Waiting task is past none. A task that waits on it already takes no second write, which a create sent again
    /// would otherwise make.
    fn wait_on(&self, item: &NewTask, name: &str, key: &str) -> Result<(), Stop> {
        let db = self.db();
        let gone = || Stop::Malformed(format!("{name} is not on the board"));
        let task = held(db, name)?.ok_or_else(gone)?;
        if task.dependencies.iter().any(|on| on == key) {
            return Ok(());
        }
        let id = board::found(db, &task.key)?.ok_or_else(gone)?;
        let record = board::drawn(db, &self.write.board, &task.key)?.ok_or_else(gone)?;
        let mut dependencies = task.dependencies;
        dependencies.push(key.to_owned());
        let comment = format!("{key} blocks this task");
        let mut changes = Map::new();
        changes.insert("dependencies".to_owned(), json!(dependencies));
        changes.insert("comment".to_owned(), json!(comment));
        let status = record.get("status").and_then(Value::as_str);
        let waiting = status.is_some_and(|status| self.write.board.is_waiting(status));
        if !waiting && record.get("startCriteria").is_some_and(truthy) {
            changes.insert("startCriteria".to_owned(), json!([]));
        }
        if ["ask", "stuck"]
            .iter()
            .any(|field| record.get(*field).is_some_and(truthy))
        {
            changes.insert("ask".to_owned(), Value::Null);
        }
        let write = TaskWrite::edit(&task.key, &item.actor, changes.clone(), &self.write.board);
        let judged = write.judge(db, self.rules)?;
        if !judged.verdict.ok {
            let mut invalid = Invalid::new("rule_refused", judged.verdict.message);
            invalid.skill = judged.verdict.skill.into();
            return Err(invalid.into());
        }
        edited(
            db,
            item,
            (&task.key, &id),
            &dependencies,
            &comment,
            &changes,
            &judged.after,
        )?;
        Ok(())
    }

    /// The task this session filed under this title within the window that waits on every task of `waits`.
    fn sent_before(&self, item: &NewTask, waits: &[String]) -> Result<Option<String>, Stop> {
        if item.session.is_empty() {
            return Ok(None);
        }
        let db = self.db();
        // the least UUIDv7 of the window's start, which bounds the read to the tasks minted since
        #[expect(
            clippy::cast_possible_truncation,
            clippy::cast_sign_loss,
            reason = "the window starts after the epoch"
        )]
        let floor = Uuid::from_u128(((self.write.since * 1000.0) as u128) << 80).to_string();
        let query = format!(
            "SELECT t.\"key\" FROM tasks t WHERE t.id >= ?1 AND t.created_on >= ?2 AND t.created_by = ?3 \
             AND t.title = ?4 AND NOT {} ORDER BY t.id",
            board::ARCHIVED
        );
        let since = stored(db, self.write.since)?;
        let found = db.query_map(
            &query,
            bound![floor, since, item.created_by, item.title],
            |row| row.get::<String>(0),
        )?;
        for key in found {
            if self.filed.iter().any(|filed| filed.as_ref() == Some(&key)) {
                continue;
            }
            let on = held(db, &key)?
                .map(|task| task.dependencies)
                .unwrap_or_default();
            if waits.iter().all(|name| on.contains(name)) {
                return Ok(Some(key));
            }
        }
        Ok(None)
    }

    /// Every refusal that needs no key, in the order a create answers them.
    fn checked(&self, item: &NewTask, waits: &[String]) -> Result<(), Refusal> {
        let db = self.db();
        let query = format!(
            "SELECT t.\"key\", coalesce((SELECT s.label FROM machine_states s WHERE s.id = (SELECT state_id FROM task_lanes WHERE task_id = t.id)), '') \
             FROM tasks t WHERE t.archived_on IS NULL AND t.title = ?1 AND t.description = ?2 \
             AND NOT coalesce((SELECT state_id FROM task_lanes WHERE task_id = t.id) IN ({}), 0) AND NOT {} ORDER BY t.id LIMIT 1",
            board::RESTING_STATE_IDS,
            board::ARCHIVED
        );
        let twin: Option<(String, String)> = db
            .query_row(&query, bound![item.title, item.description], |row| {
                Ok((row.get(0)?, row.get(1)?))
            })
            .optional()?;
        if let Some((task, lane)) = twin {
            return Err(refused("open_twin", json!({ "task": task, "lane": lane })));
        }
        if item.barred {
            return Err(refused("barred", json!({})));
        }
        if item.claim
            && let Some(holds) = self.holds(item)?
        {
            return Err(refused("session_holds", json!({ "holds": holds })));
        }
        // a task filed already held takes no session another task's row names
        if let Some(holder) = item.row.get("assignee").and_then(Value::as_str)
            && !holder.is_empty()
            && let Some(holds) = db
                .query_row(HELD_ELSEWHERE, bound!["", holder], |row| {
                    row.get::<String>(0)
                })
                .optional()?
        {
            return Err(refused("session_holds", json!({ "holds": holds })));
        }
        if !item.milestone.is_empty() {
            let open: bool = db.query_row(
                "SELECT EXISTS (SELECT 1 FROM milestones WHERE \"key\" = ?1 AND NOT archived)",
                bound![item.milestone],
                |row| row.get(0),
            )?;
            if !open {
                return Err(refused(
                    "unknown_milestone",
                    json!({ "milestone": item.milestone }),
                ));
            }
        }
        let unknown = unknown(db, &item.dependencies)?;
        if !unknown.is_empty() {
            return Err(refused("unknown_dependency", json!({ "tasks": unknown })));
        }
        self.blockable(item, waits)?;
        if self.write.cohort_milestone && self.write.tasks.len() > 1 && item.milestone.is_empty() {
            let error = format!(
                "{}: a batch of two or more tasks is a cohort and needs a `milestone` on each spec",
                item.title
            );
            return Err(refused("rules", json!({ "error": error, "skill": "" })));
        }
        if !item.unfit.is_empty() {
            return Err(refused(
                "rules",
                json!({ "error": item.unfit, "skill": "" }),
            ));
        }
        Ok(())
    }

    /// Another task the claiming session holds in the working lane.
    fn holds(&self, item: &NewTask) -> rusqlite::Result<Option<String>> {
        let Some(working) = &self.write.working else {
            return Ok(None);
        };
        self.db()
            .query_row(
                "SELECT t.\"key\" FROM tasks t JOIN machine_states s ON s.id = (SELECT state_id FROM task_lanes WHERE task_id = t.id) \
                 WHERE t.archived_on IS NULL AND s.key = ?1 AND EXISTS (SELECT 1 FROM session_tasks c \
                 WHERE c.task_id = t.id AND c.claimed_on IS NOT NULL \
                 AND c.session IN (SELECT value FROM json_each(?2))) \
                 ORDER BY t.id LIMIT 1",
                bound![working, to_text(&item.holding)],
                |row| row.get(0),
            )
            .optional()
    }

    /// Each task `blocks` names is open in a lane that can wait, and none is one the new task reaches.
    fn blockable(&self, item: &NewTask, waits: &[String]) -> Result<(), Refusal> {
        let db = self.db();
        let mut named: Vec<&String> = Vec::new();
        for name in &item.blocks {
            if named.contains(&name) {
                continue;
            }
            named.push(name);
            let task = match open(held(db, name)?) {
                Ok(task) => task,
                Err(code) => return Err(refused(code, json!({ "task": name }))),
            };
            let lane = task.lane.unwrap_or_default();
            if !self.write.blockable.contains(&lane) {
                return Err(refused(
                    "not_blockable",
                    json!({ "task": name, "state": lane }),
                ));
            }
            for dependency in item.dependencies.iter().chain(waits) {
                if let Some(chain) = route(db, dependency, &task.key)? {
                    return Err(refused(
                        "block_cycle",
                        json!({ "on": name, "chain": chain }),
                    ));
                }
            }
        }
        Ok(())
    }

    /// Draw the task's key, judge it and save it.
    fn file(
        &mut self,
        item: &'a NewTask,
        waits: &[String],
        judged: Option<(String, Verdict, Task)>,
    ) -> Result<String, Refusal> {
        let db = self.db();
        let number: i64 = db.query_row(
            "INSERT INTO task_counters (id, prefix, last_number) VALUES (?1, lower(?2), 1) \
             ON CONFLICT (prefix) DO UPDATE SET last_number = last_number + 1 RETURNING last_number",
            bound![Uuid::now_v7().to_string(), self.write.prefix],
            |row| row.get(0),
        )?;
        let key = format!("{}-{number}", self.write.prefix);
        let (verdict, task) = match judged {
            // a task filed or edited since the judgement, in this batch too, may change the verdict
            Some((drawn, verdict, task)) if self.stamp == Some(newest(db)?) && drawn == key => {
                (verdict, task)
            }
            _ => match verdict(db, self.rules, &self.write.board, item, &key, waits) {
                // a task the rules cannot read is refused alone, as the others of its batch are filed
                Err(Stop::Malformed(reason)) => {
                    return Err(refused("rules", json!({ "error": reason, "skill": "" })));
                }
                judged => judged?,
            },
        };
        if !verdict.ok {
            return Err(refused(
                "rules",
                json!({ "error": verdict.message, "skill": verdict.skill, "rule": verdict.rule }),
            ));
        }
        let apart = self.stands_apart(item);
        self.draft(item, &key, waits, &task)?;
        if !apart {
            self.store()?;
        }
        Ok(key)
    }

    /// Add the task to the ones whose rows wait.
    fn draft(
        &mut self,
        item: &'a NewTask,
        key: &str,
        waits: &[String],
        task: &Task,
    ) -> Result<(), Stop> {
        let db: &dyn Store = self.store;
        let mut row = item.row.clone();
        let mut seed = item.seed.clone();
        // what entering the lane filled
        for (field, value) in &task.front {
            if TEXTS.contains(&field.as_str())
                && !item.front.contains_key(field)
                && row.get(field).is_some_and(Value::is_null)
                && truthy(value)
            {
                row.insert(field.clone(), value.clone());
                seed.insert(field.clone(), value.clone());
            }
        }
        let uuid = row
            .get("uuid")
            .and_then(Value::as_str)
            .filter(|uuid| !uuid.is_empty())
            .ok_or_else(|| Stop::Malformed("a new task names no uuid".to_owned()))?
            .to_owned();
        let dependencies: Vec<String> = item.dependencies.iter().chain(waits).cloned().collect();
        seed.insert("dependencies".to_owned(), json!(dependencies));
        let now = now();
        let (state, _) = state_of(db, &item.lane, &item.status)?;
        let columns = columns(db, item, key, &uuid, state.as_deref(), &row, now)?;
        self.unstored.push(Drafted {
            item,
            key: key.to_owned(),
            uuid,
            columns,
            row,
            seed,
            dependencies,
            now,
        });
        Ok(())
    }

    /// Store the tasks whose rows wait: their rows and criteria together, then in order each one's dependencies, the
    /// events and the lane move its creation raises.
    fn store(&mut self) -> Result<(), Stop> {
        let drafted = std::mem::take(&mut self.unstored);
        let db: &dyn Store = self.store;
        insert(db, &drafted)?;
        for task in drafted {
            let (item, key, uuid) = (task.item, task.key.as_str(), task.uuid.as_str());
            children(db, uuid, key, &task.row, &task.dependencies)?;
            let lists = ["references", "documentation"];
            if lists.iter().any(|list| !texts(&task.row, list).is_empty()) {
                listed::restate(db, Parent::Task(uuid), &item.by)?;
            }
            for (field, kind) in relations::KINDS {
                let target = task.row.get(field).and_then(Value::as_str);
                relations::relate(db, uuid, kind, target)?;
            }
            raise(
                db,
                (&item.depth, &item.actor),
                (key, uuid),
                &["TaskCreated".to_owned(), "TaskKeyed".to_owned()],
                vec![
                    (1, "TaskKeyed", json!({ "key": key })),
                    (2, "TaskCreated", Value::Object(task.seed)),
                ],
            )?;
            let by = (item.actor.as_str(), item.by.as_str());
            state_changes::record(db, uuid, None, by, &["TaskCreated"])?;
            self.moved(item, key, task.now)?;
        }
        Ok(())
    }

    /// Record the move into the lane the task is created in.
    fn moved(&mut self, item: &NewTask, key: &str, at: f64) -> Result<(), Stop> {
        let Some([actor, session, harness]) = &item.who else {
            return Ok(());
        };
        if item.lane.is_empty() {
            return Ok(());
        }
        let kind = item
            .row
            .get("type")
            .and_then(Value::as_str)
            .unwrap_or_default();
        let mut entry = Map::new();
        entry.insert("task".to_owned(), json!(key));
        entry.insert("lane".to_owned(), json!(item.lane));
        entry.insert("time".to_owned(), json!(at));
        for (name, value) in [
            ("actor", actor.as_str()),
            ("session", session),
            ("harness", harness),
            ("type", kind),
        ] {
            if !value.is_empty() {
                entry.insert(name.to_owned(), json!(value));
            }
        }
        self.log.lane(
            self.store,
            (&format!("{key}@{}@{at:?}", item.lane), key, &item.lane),
            at,
            actor,
            item.logged.then_some(&entry),
        )
    }
}

/// The columns of the task's row, without the position it is written at.
fn columns(
    db: &dyn Store,
    item: &NewTask,
    key: &str,
    uuid: &str,
    state: Option<&str>,
    row: &Map<String, Value>,
    now: f64,
) -> Result<Vec<(&'static str, Sql)>, Stop> {
    let at = stored(db, now)?;
    // the key `file` drew is `<prefix>-<number>`: the store holds the two beside it
    let (label, number) = key
        .rsplit_once('-')
        .and_then(|(label, number)| Some((label, number.parse::<i64>().ok()?)))
        .ok_or_else(|| Stop::Malformed(format!("{key} is not a task key")))?;
    let done: bool = db.query_row(
        &format!("SELECT coalesce(?1 IN ({}), 0)", board::RESTING_STATE_IDS),
        bound![state.map(str::to_owned)],
        |found| found.get(0),
    )?;
    let text = |value: Option<&str>| value.map_or(Sql::Null, |value| Sql::Text(value.to_owned()));
    let creator = row
        .get("created_by")
        .and_then(Value::as_str)
        .filter(|name| !name.is_empty())
        .or_else(|| Some(item.by.as_str()).filter(|by| !by.is_empty()));
    let milestone: Option<String> = db
        .query_row(
            "SELECT id FROM milestones WHERE \"key\" = ?1",
            bound![item.milestone],
            |found| found.get(0),
        )
        .optional()?;
    let mut columns: Vec<(&'static str, Sql)> = vec![
        ("id", Sql::Text(uuid.to_owned())),
        ("key", Sql::Text(key.to_owned())),
        ("key_label", Sql::Text(label.to_owned())),
        ("key_number", Sql::Integer(number)),
        ("version", Sql::Integer(2)),
        ("created_on", Sql::Text(at.clone())),
        ("updated_on", Sql::Text(at.clone())),
        ("entered_on", Sql::Text(at.clone())),
        ("completed_on", if done { Sql::Text(at) } else { Sql::Null }),
        ("state_id", text(state)),
        ("milestone_id", text(milestone.as_deref())),
        ("updated_by", Sql::Text(item.by.clone())),
        ("comments", Sql::Text("[]".to_owned())),
    ];
    for name in TEXTS {
        let held = if name == "created_by" {
            text(creator)
        } else {
            text(row.get(name).and_then(Value::as_str))
        };
        columns.push((name, held));
    }
    for name in NUMBERS {
        let held = row.get(name).and_then(Value::as_i64);
        columns.push((name, held.map_or(Sql::Null, Sql::Integer)));
    }
    for name in DOCUMENTS {
        columns.push((name, Sql::Text(document(row, name))));
    }
    Ok(columns)
}

/// Insert the rows of `drafted`, all in one statement, with their criteria in the next.
fn insert(db: &dyn Store, drafted: &[Drafted]) -> Result<(), Stop> {
    let Some(first) = drafted.first() else {
        return Ok(());
    };
    // every row has the same columns
    let on_row = |(name, _): &&(&str, Sql)| *name != "state_id"; // the board row holds it
    let names: Vec<String> = first
        .columns
        .iter()
        .filter(on_row)
        .map(|(name, _)| format!("\"{name}\""))
        .collect();
    let marks = format!("({}, ?)", vec!["?"; names.len()].join(", "));
    let mut seq = newest(db)?;
    let mut values = Vec::new();
    for task in drafted {
        seq += 2;
        let held = task.columns.iter().filter(on_row);
        values.extend(held.map(|(_, value)| value.clone()));
        values.push(Sql::Integer(seq));
    }
    db.execute(
        &format!(
            "INSERT INTO tasks ({}, \"seq\") VALUES {}",
            names.join(", "),
            vec![marks; drafted.len()].join(", ")
        ),
        &values,
    )?;
    for task in drafted {
        if let Some((_, state)) = task.columns.iter().find(|(name, _)| *name == "state_id") {
            place(db, &task.uuid, state.clone())?;
        }
    }
    let criteria: Vec<(&str, &Value)> = drafted
        .iter()
        .flat_map(|task| {
            let held = task.row.get("criteria").and_then(Value::as_array);
            let held = held.into_iter().flatten();
            held.map(|item| (task.uuid.as_str(), item))
        })
        .collect();
    criterion_rows::add_criteria(db, &criteria)?;
    // a task filed already held, as an import is, holds its session row
    for task in drafted {
        let holder = task.row.get("assignee").and_then(Value::as_str);
        if let Some(holder) = holder.filter(|holder| !holder.is_empty()) {
            db.execute(
                &format!(
                    "INSERT OR IGNORE INTO session_tasks (id, harness, session, task_id, at, state, claimed_on) \
                     VALUES (?1, 'claude-code', ?2, ?3, ?4, '{WORKING}', ?4)"
                ),
                bound![Uuid::now_v7().to_string(), holder, task.uuid, stored(db, task.now)?],
            )?;
        }
    }
    Ok(())
}

/// The dependency rows, and the rows that named the task before a row held it.
fn children(
    db: &dyn Store,
    uuid: &str,
    key: &str,
    row: &Map<String, Value>,
    dependencies: &[String],
) -> rusqlite::Result<()> {
    child_rows(
        db,
        uuid,
        (dependencies, &texts(row, "dependency_needs")),
        &Map::new(),
        false,
    )?;
    let entries = row.get("start_criteria").unwrap_or(&Value::Null);
    add_entry_waits(db, uuid, entries, &HashMap::new())?;
    criterion_rows::save_pushbacks(db, uuid, entries)?;
    // none waits on a task just filed
    if !dependencies.is_empty() {
        mark_done(db, uuid)?;
    }
    for (table, extra) in [
        ("machine_events", ""),
        ("machine_tasks", ", subject_kind = 'task'"),
    ] {
        for name in [key, uuid] {
            db.execute(
                &format!(
                    "UPDATE OR IGNORE {table} SET task_id = ?2, run = NULL{extra} WHERE run = ?1 AND task_id IS NULL"
                ),
                bound![name, uuid],
            )?;
        }
    }
    Ok(())
}

/// Save the edit that made the task `uuid` wait: its dependencies, the waits and question it cleared, its comment and
/// the events they raise.
fn edited(
    db: &dyn Store,
    item: &NewTask,
    (key, uuid): (&str, &str),
    dependencies: &[String],
    comment: &str,
    changes: &Map<String, Value>,
    after: &Task,
) -> Result<(), Stop> {
    let now = now();
    let at = stored(db, now)?;
    let mut fields = Map::new();
    fields.insert("dependencies".to_owned(), json!(dependencies));
    if changes.contains_key("startCriteria") {
        let stored = after.front.get("start_criteria").cloned();
        let stored = stored.unwrap_or_else(|| json!([]));
        db.execute(
            "UPDATE tasks SET start_criteria = ?2 WHERE id = ?1",
            bound![uuid, to_text(&kept(&stored))],
        )?;
        save_entry_waits(db, uuid, &stored)?;
        fields.insert("start_criteria".to_owned(), stored);
    }
    if changes.contains_key("ask") {
        db.execute(
            "UPDATE tasks SET ask = 'null', stuck = 'null' WHERE id = ?1",
            bound![uuid],
        )?;
        fields.insert("ask".to_owned(), Value::Null);
        fields.insert("stuck".to_owned(), Value::Null);
    }
    if let Some(target) = dependencies
        .last()
        .map(|name| board::found(db, name))
        .transpose()?
        .flatten()
    {
        let n = db.query_row(
            "SELECT coalesce(max(n) + 1, 0) FROM task_relations WHERE task_id = ?1 AND type = 'DEPENDS_ON_TASK'",
            bound![uuid],
            |row| row.get(0),
        )?;
        depend(db, uuid, &target, n)?;
    }
    add_comment(db, uuid, (&at, &item.actor, &item.by, comment), false)?;
    let version = touched(db, uuid, 2, &at, &item.by)?;
    mark_done(db, uuid)?;
    let mut names: Vec<String> = fields.keys().cloned().collect();
    names.push("CommentAdded".to_owned());
    names.sort();
    raise(
        db,
        (&item.depth, &item.actor),
        (key, uuid),
        &names,
        vec![
            (version - 1, "FieldsEdited", json!({ "changes": fields })),
            (version, "CommentAdded", json!({ "text": comment })),
        ],
    )?;
    Ok(())
}

/// Move the row `uuid` on by `events` versions, last changed at `at` by `by`, and give the version it reaches.
pub fn touched(
    db: &dyn Store,
    uuid: &str,
    events: i64,
    at: &str,
    by: &str,
) -> rusqlite::Result<i64> {
    db.query_row(
        "UPDATE tasks SET version = version + ?2, seq = ?3, updated_on = ?4, updated_by = ?5 WHERE id = ?1 \
         RETURNING version",
        bound![uuid, events, newest(db)? + events, at, by],
        |row| row.get(0),
    )
}

/// Make the task `uuid` wait on `target`, its `n`th dependency.
pub(crate) fn depend(db: &dyn Store, uuid: &str, target: &str, n: i64) -> rusqlite::Result<()> {
    db.execute(
        "INSERT INTO task_relations (task_id, related_task_id, n, type, id) VALUES (?1, ?2, ?3, 'DEPENDS_ON_TASK', ?4)",
        bound![uuid, target, n, Uuid::now_v7().to_string()],
    )?;
    Ok(())
}

/// Restate `met` on the dependency rows of the task `uuid` and on those of the tasks waiting on it.
pub fn mark_done(db: &dyn Store, uuid: &str) -> rusqlite::Result<()> {
    restate_met(db, Some(uuid))
}

/// Restate `met` on the dependency rows `mark_done` names, or on every one with no task.
pub(crate) fn restate_met(db: &dyn Store, uuid: Option<&str>) -> rusqlite::Result<()> {
    // one task's rows are found by index, which an `?1 IS NULL OR` in front of them would turn into a scan of every wait
    let rows_of_task = match uuid {
        Some(_) => "(task_id = ?1 OR related_task_id = ?1)",
        None => "?1 IS NULL",
    };
    db.execute(
        &format!(
            "UPDATE task_relations SET released_on = CASE WHEN released_on IS NULL THEN \
             (SELECT coalesce(completed_on, archived_on, updated_on) FROM tasks WHERE id = task_relations.related_task_id) END \
             WHERE type = 'DEPENDS_ON_TASK' AND {rows_of_task} AND (released_on IS NOT NULL) IS NOT \
             (SELECT t.archived_on IS NOT NULL OR coalesce((SELECT state_id FROM task_lanes WHERE task_id = t.id) IN ({ENDS}), 0) \
             FROM tasks t WHERE t.id = task_relations.related_task_id)",
            ENDS = board::END_STATE_IDS
        ),
        bound![uuid.map(str::to_owned)],
    )?;
    Ok(())
}

/// Whether the Start Criteria entry is a wait: a `task_relations` row holds it, and `tasks.start_criteria` does not.
fn is_wait(entry: &Value) -> bool {
    dependency_type(entry).is_some()
}

/// The `task_relations` type of the row that holds the wait `entry`, none for an entry that is no wait.
fn dependency_type(entry: &Value) -> Option<&'static str> {
    match entry["kind"].as_str() {
        Some(criteria_kind::EVENT) => Some("DEPENDS_ON_EVENT"),
        Some(criteria_kind::MILESTONE) => Some("DEPENDS_ON_MILESTONE"),
        _ => None,
    }
}

/// The Start Criteria `held` as `tasks.start_criteria` stores them, without the waits and pushbacks.
pub(crate) fn kept(held: &Value) -> Value {
    match held.as_array() {
        Some(entries) => entries
            .iter()
            .filter(|entry| !is_wait(entry) && entry["kind"] != criteria_kind::PUSHBACK)
            .cloned()
            .collect(),
        None => held.clone(),
    }
}

/// Make the wait and pushback rows of the task `uuid` the entries the Start Criteria `held` hold, each at its place.
pub(crate) fn save_entry_waits(db: &dyn Store, uuid: &str, held: &Value) -> rusqlite::Result<()> {
    // the release time each released entry holds, which this save keeps
    let released: HashMap<String, String> = db
        .query_map(
            "SELECT entry ->> 'id', released_on FROM task_relations WHERE task_id = ?1 \
             AND type IN ('DEPENDS_ON_EVENT', 'DEPENDS_ON_MILESTONE') AND released_on IS NOT NULL",
            bound![uuid],
            |row| Ok((row.get::<String>(0)?, row.get::<String>(1)?)),
        )?
        .into_iter()
        .collect();
    db.execute(
        "DELETE FROM task_relations WHERE task_id = ?1 AND type IN ('DEPENDS_ON_EVENT', 'DEPENDS_ON_MILESTONE')",
        bound![uuid],
    )?;
    add_entry_waits(db, uuid, held, &released)?;
    criterion_rows::save_pushbacks(db, uuid, held)
}

/// `save_entry_waits` of a task that holds no such rows. A met entry keeps the release time `released` holds for its
/// id, and takes the task's last change time when it holds none.
fn add_entry_waits(
    db: &dyn Store,
    uuid: &str,
    held: &Value,
    released: &HashMap<String, String>,
) -> rusqlite::Result<()> {
    for (n, entry) in (0_i64..).zip(held.as_array().into_iter().flatten()) {
        let Some(kind) = dependency_type(entry) else {
            continue;
        };
        db.execute(
            "INSERT INTO task_relations (id, task_id, type, n, released_on, entry) VALUES (?1, ?2, ?3, ?4, \
             CASE WHEN ?5 THEN coalesce(?6, (SELECT updated_on FROM tasks WHERE id = ?2)) END, ?7)",
            bound![
                Uuid::now_v7().to_string(),
                uuid,
                kind,
                n,
                truthy(&entry["met"]),
                entry["id"].as_str().and_then(|id| released.get(id)).cloned(),
                to_text(entry),
            ],
        )?;
    }
    Ok(())
}

/// Whether any policy is on, so that a moment has something to be judged by.
pub(crate) fn policies_on(db: &dyn Store) -> rusqlite::Result<bool> {
    // every write of a version adds a row: one of each policy's holds its document
    db.query_row(
        "SELECT EXISTS (SELECT 1 FROM policies p JOIN policy_versions v ON v.id = \
         (SELECT w.id FROM policy_versions w WHERE w.hash = p.hash AND w.policy_id = p.id LIMIT 1) \
         WHERE json_extract(v.document, '$.on'))",
        bound![],
        |row| row.get(0),
    )
}

/// Queue the change entry of a task write and, while a policy is on, the moment each of its `events` raises, each a
/// `(version, type, payload)`; `changed` names the fields set and the other events.
pub fn raise(
    db: &dyn Store,
    (depth, actor): (&str, &str),
    (key, uuid): (&str, &str),
    changed: &[String],
    events: Vec<(i64, &str, Value)>,
) -> rusqlite::Result<()> {
    let on = policies_on(db)?;
    let version = events.last().map_or(0, |event| event.0);
    for (version, kind, payload) in events.into_iter().filter(|_| on) {
        let mut fields =
            json!({ "task": uuid, "type": kind, "payload": payload, "version": version });
        if let Ok(depth) = depth.parse::<u64>() {
            fields["depth"] = json!(depth);
        }
        let id = format!("moment:{}", Uuid::now_v7().simple());
        queue(db, "task:moments", &id, &fields)?;
    }
    let fields = json!({ "task": key, "writer": actor, "fields": changed, "version": version });
    let id = format!("task:changes:{}", Uuid::now_v7().simple());
    queue(db, "task:changes", &id, &fields)?;
    Ok(())
}

/// The id of the board state of `lane`, declared with no role when the machine has none.
pub(crate) fn state_of(
    db: &dyn Store,
    lane: &str,
    status: &str,
) -> rusqlite::Result<(Option<String>, bool)> {
    if status.is_empty() {
        return Ok((None, false));
    }
    let board = machine_id(db, "board")?;
    let find = || {
        db.query_row(
            "SELECT id FROM machine_states WHERE machine_id = ?1 AND \
             (key = ?2 OR lower(label) = lower(?3) OR lower(key) = lower(?3)) ORDER BY key != ?2 LIMIT 1",
            bound![board, lane, status],
            |row| row.get(0),
        )
        .optional()
    };
    if let Some(found) = find()? {
        return Ok((Some(found), false));
    }
    declare_state(db, &board, status)?;
    Ok((find()?, true))
}

/// The harness the writer `by` names, `""` for one that names none: `<harness>:<session>`, or a cloud session's alone.
pub(crate) fn harness_of(by: &str) -> &str {
    match by.split_once(':') {
        Some((harness, _)) => harness,
        // `contracts.requests.writer.CLOUD`: a cloud session names no session
        None if by == "claude-cloud" => by,
        None => "",
    }
}

/// Add `text` to the comments of the task `uuid`, numbered after the ones it holds, as the writer `by` made it;
/// `park_note` marks a park's note.
pub(crate) fn add_comment(
    db: &dyn Store,
    uuid: &str,
    (at, actor, by, text): (&str, &str, &str, &str),
    park_note: bool,
) -> rusqlite::Result<()> {
    db.execute(
        "INSERT INTO task_comments (task_id, n, at, actor, text, id, park_note, harness) \
         SELECT ?1, coalesce(max(n), 0) + 1, ?2, ?3, ?4, ?5, ?6, ?7 FROM task_comments WHERE task_id = ?1",
        bound![
            uuid,
            at,
            actor,
            text,
            Uuid::now_v7().to_string(),
            park_note,
            harness_of(by)
        ],
    )?;
    Ok(())
}

/// The texts the row's `name` list holds.
pub(crate) fn texts(row: &Map<String, Value>, name: &str) -> Vec<String> {
    row.get(name)
        .and_then(Value::as_array)
        .into_iter()
        .flatten()
        .filter_map(|entry| entry.as_str().map(str::to_owned))
        .collect()
}

/// Make the criteria, dependency and criterion wait rows of the task `uuid` the ones `criteria`, `dependencies` and
/// `needs` list, `marks` naming the kind and source of a dependency by its lowercased key. `held` is whether a row
/// held the task before this write.
pub(crate) fn child_rows(
    db: &dyn Store,
    uuid: &str,
    (dependencies, needs): (&[String], &[String]),
    marks: &Map<String, Value>,
    held: bool,
) -> rusqlite::Result<()> {
    let mut targets: Vec<(String, Option<&Value>)> = Vec::new();
    for name in dependencies {
        if let Some(target) = board::found(db, name)?
            && target != uuid
            && !targets.iter().any(|(held, _)| *held == target)
        {
            targets.push((target, marks.get(&name.to_lowercase())));
        }
    }
    for (n, (target, mark)) in (0_i64..).zip(&targets) {
        let kind = mark
            .and_then(|mark| mark["kind"].as_str())
            .unwrap_or("task");
        let source = mark
            .and_then(|mark| mark["source"].as_str())
            .map(str::to_owned);
        db.execute(
            "INSERT INTO task_relations (task_id, related_task_id, n, dependency_kind, source, id, type) \
             VALUES (?1, ?2, ?3, ?4, ?5, ?6, 'DEPENDS_ON_TASK') ON CONFLICT (task_id, related_task_id, type) DO UPDATE SET \
             n = excluded.n, dependency_kind = excluded.dependency_kind, source = excluded.source",
            bound![
                uuid,
                target,
                n,
                kind,
                source,
                Uuid::now_v7().to_string()
            ],
        )?;
    }
    if held {
        let kept: Vec<&String> = targets.iter().map(|(target, _)| target).collect();
        db.execute(
            "DELETE FROM task_relations WHERE task_id = ?1 AND type = 'DEPENDS_ON_TASK' AND related_task_id NOT IN \
             (SELECT value FROM json_each(?2))",
            bound![uuid, to_text(&kept)],
        )?;
    }
    criterion_rows::save_waits(db, uuid, needs, held)?;
    Ok(())
}
