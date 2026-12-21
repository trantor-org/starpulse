//! What a park or a dependency edit reads of the rest of the store (`views/application/commands/lifecycle.py`,
//! `bridge/last_event.py`), judged again in the write's own transaction, where nothing else can change under it.

use rusqlite::{Connection, OptionalExtension, params};
use serde::Deserialize;
use serde_json::{Value, json};

use crate::board;
use crate::create::{held, open, route, unknown};

const PULL_EVENTS: [&str; 4] = [
    "merged",
    "checks.passed",
    "checks.failing",
    "checks.pending",
];
const JOB_ENDS: [&str; 2] = ["succeeded", "failed"];

/// What the write makes its task wait on.
#[derive(Deserialize)]
#[serde(default, deny_unknown_fields)]
#[derive(Default)]
pub(crate) struct Waits {
    /// The tasks a park waits on, and the `TASK-N#K` criteria it waits for.
    tasks: Vec<String>,
    needs: Vec<String>,
    /// The event subjects a park waits for.
    events: Vec<String>,
    /// The tasks an edit makes the task depend on.
    depends: Vec<String>,
}

impl Waits {
    /// Why the store as it stands refuses these waits of the task `key`, as `{refused, ...}`; none while it takes them.
    pub(crate) fn refusal(
        &self,
        db: &Connection,
        (key, uuid): (&str, &str),
    ) -> rusqlite::Result<Option<Value>> {
        for name in &self.tasks {
            if let Err(code) = open(held(db, name)?) {
                return Ok(Some(json!({ "refused": code, "task": name })));
            }
            if let Some(mut chain) = route(db, name, key)? {
                chain.insert(0, key.to_owned());
                return Ok(Some(
                    json!({ "refused": "wait_cycle", "task": key, "on": name, "chain": chain }),
                ));
            }
        }
        for need in &self.needs {
            if let Some(refusal) = open_criterion(db, need)? {
                return Ok(Some(refusal));
            }
        }
        for subject in &self.events {
            if let Some(reason) = never_fires(db, subject)? {
                return Ok(Some(json!({ "refused": "never_fires", "reason": reason })));
            }
        }
        if !self.events.is_empty() {
            let open = open_dependencies(db, uuid)?;
            if !open.is_empty() {
                return Ok(Some(
                    json!({ "refused": "waits_on_open", "task": key, "waits": open }),
                ));
            }
        }
        let unknown = unknown(db, &self.depends)?;
        Ok((!unknown.is_empty())
            .then(|| json!({ "refused": "unknown_dependency", "tasks": unknown })))
    }
}

/// Why the need `TASK-N#K` names no criterion still to be checked.
fn open_criterion(db: &Connection, need: &str) -> rusqlite::Result<Option<Value>> {
    let (name, number) = need.split_once('#').unwrap_or((need, ""));
    let place = number
        .bytes()
        .all(|digit| digit.is_ascii_digit())
        .then(|| number.parse::<i64>().ok())
        .flatten()
        .filter(|place| *place > 0);
    let checked: Option<bool> = match (place, board::found(db, name)?) {
        (Some(place), Some(id)) => db
            .query_row(
                "SELECT checked FROM task_criteria WHERE task_id = ?1 AND kind = 'ac' ORDER BY n LIMIT 1 OFFSET ?2",
                params![id, place - 1],
                |row| row.get(0),
            )
            .optional()?,
        _ => None,
    };
    let code = match checked {
        None => "no_criterion",
        Some(true) => "criterion_checked",
        Some(false) => return Ok(None),
    };
    Ok(Some(
        json!({ "refused": code, "task": name, "number": number }),
    ))
}

/// The tasks the task `uuid` still waits on.
fn open_dependencies(db: &Connection, uuid: &str) -> rusqlite::Result<Vec<String>> {
    db.prepare_cached(
        "SELECT target.\"key\" FROM task_dependencies d JOIN tasks target ON target.id = d.depends_on_task_id \
         WHERE d.task_id = ?1 AND NOT d.done ORDER BY d.n",
    )?
    .query_map([uuid], |row| row.get(0))?
    .collect()
}

/// `value` as one subject token.
fn token(value: &str) -> String {
    let safe = |letter: char| letter.is_ascii_alphanumeric() || letter == '_' || letter == '-';
    let mut written = String::new();
    let mut run = false;
    for letter in value.chars() {
        if safe(letter) {
            written.push(letter);
            run = false;
        } else if !run {
            written.push('_');
            run = true;
        }
    }
    written.trim_matches('_').to_owned()
}

/// The run `run` of `entity` as a wait on it is matched: two spellings of an alert rule that differ only in case and
/// punctuation are one rule.
fn wait_key(entity: &str, run: &str) -> String {
    if entity != "alert" || run.contains('.') {
        return run.to_owned();
    }
    run.chars()
        .filter(|letter| letter.is_alphanumeric())
        .flat_map(char::to_lowercase)
        .collect()
}

/// Whether `entity` has recorded an event of the run a subject spells `run`; the events store the name untokenized.
fn recorded(db: &Connection, entity: &str, run: &str) -> rusqlite::Result<bool> {
    let sought = wait_key(entity, run);
    let mut runs = db.prepare_cached(
        "SELECT run FROM machine_events WHERE machine_id = (SELECT id FROM machines WHERE name = ?1) \
         AND run IS NOT NULL GROUP BY run ORDER BY max(seq) DESC",
    )?;
    let mut rows = runs.query([entity])?;
    while let Some(row) = rows.next()? {
        let name: String = row.get(0)?;
        if wait_key(entity, &token(&name)) == sought {
            return Ok(true);
        }
    }
    db.query_row(
        "SELECT EXISTS (SELECT 1 FROM machine_events WHERE machine_id = (SELECT id FROM machines WHERE name = ?1) \
         AND run = ?2)",
        [entity, run],
        |row| row.get(0),
    )
}

/// Why a wait on the readable `subject` (`starpulse.<board>.<entity>.<run>.<event>`) may never release.
fn never_fires(db: &Connection, subject: &str) -> rusqlite::Result<Option<String>> {
    let mut parts = subject.splitn(5, '.').skip(2);
    let (Some(entity), Some(run), Some(event)) = (parts.next(), parts.next(), parts.next()) else {
        return Ok(None); // the caller refuses a subject of any other shape
    };
    if entity == "pr" {
        if !PULL_EVENTS.contains(&event) {
            return Ok(Some(format!(
                "pull request {run} publishes merged and checks.<passed|failing|pending>, so {subject} never fires"
            )));
        }
        // a subject names no repository, so two that hold the number leave no row the one it means
        let held: i64 = db.query_row(
            "SELECT count(*) FROM (SELECT 1 FROM pull_requests WHERE number = CAST(?1 AS INTEGER) LIMIT 2)",
            [run],
            |row| row.get(0),
        )?;
        return Ok((held != 1).then(|| {
            format!("pull request {run} is not in the pull store, or two repositories hold one, so {subject} may never fire")
        }));
    }
    if entity != "job" {
        return Ok((!recorded(db, entity, run)?).then(|| {
            format!(
                "{entity} {run} has recorded no event, so {subject} may never fire; wait on a subject that has fired, \
                 or on a task with `--until-task TASK-N`"
            )
        }));
    }
    if !JOB_ENDS.contains(&event) {
        return Ok(Some(format!(
            "job {run} ends {}, so {subject} never fires",
            JOB_ENDS.join(" or ")
        )));
    }
    let declared = token(&format!("{run}:declared"));
    if recorded(db, entity, run)? || recorded(db, entity, &declared)? {
        return Ok(None);
    }
    Ok(Some(format!(
        "job {run} has announced nothing, so {subject} never fires; a job reports its runs once it declares it does"
    )))
}
