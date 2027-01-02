//! What a park or a dependency edit reads of the rest of the store, judged in the write's own transaction, where nothing
//! else can change under it.

use rusqlite::OptionalExtension;
use serde::Deserialize;
use serde_json::{Value, json};
use starpulse_engine::{Store, bound};

use crate::board;
use crate::create::{held, open, route, unknown};

const PULL_EVENTS: [&str; 4] = [
    "merged",
    "checks.passed",
    "checks.failing",
    "checks.pending",
];
/// As the bridge publishes them: the run statuses lowercased.
const JOB_ENDS: [&str; 2] = ["succeeded", "failed"];

/// What the write makes its task wait on.
#[derive(Clone, Default, Deserialize)]
#[serde(default, deny_unknown_fields)]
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
    /// The waits of a park: on tasks and the criteria of `needs`, or on events.
    pub(crate) fn of_park(tasks: Vec<String>, needs: Vec<String>, events: Vec<String>) -> Self {
        Self {
            tasks,
            needs,
            events,
            depends: Vec::new(),
        }
    }

    /// Why the store as it stands refuses these waits of the task `key`, as `{refused, ...}`; none while it takes them.
    pub(crate) fn refusal(&self, db: &dyn Store, key: &str) -> rusqlite::Result<Option<Value>> {
        if !self.tasks.is_empty() {
            // the task may be named by its id or an alias, and a dependency chain leads to keys
            let target = held(db, key)?.map_or_else(|| key.to_owned(), |task| task.key);
            for name in &self.tasks {
                if name.to_lowercase() == key.to_lowercase() {
                    return Ok(Some(json!({ "refused": "self_wait", "task": key })));
                }
                if let Err(code) = open(held(db, name)?) {
                    return Ok(Some(json!({ "refused": code, "task": name })));
                }
                if let Some(mut chain) = route(db, name, &target)? {
                    chain.insert(0, key.to_owned());
                    return Ok(Some(
                        json!({ "refused": "wait_cycle", "task": key, "on": name, "chain": chain }),
                    ));
                }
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
        let unknown = unknown(db, &self.depends)?;
        Ok((!unknown.is_empty())
            .then(|| json!({ "refused": "unknown_dependency", "tasks": unknown })))
    }
}

/// Why the need `TASK-N#K` names no criterion still to be checked.
fn open_criterion(db: &dyn Store, need: &str) -> rusqlite::Result<Option<Value>> {
    let (name, number) = need.split_once('#').unwrap_or((need, ""));
    let numbered = number
        .bytes()
        .all(|digit| digit.is_ascii_digit())
        .then(|| number.parse::<i64>().ok())
        .flatten()
        .filter(|numbered| *numbered > 0);
    let id = board::found(db, name)?;
    let checked: Option<bool> = match (numbered, &id) {
        (Some(numbered), Some(id)) => db
            .query_row(
                &format!(
                    "SELECT checked FROM {} WHERE task_id = ?1 AND n = ?2",
                    board::CRITERION_ITEMS
                ),
                bound![id, numbered],
                |row| row.get(0),
            )
            .optional()?,
        _ => None,
    };
    Ok(match checked {
        None => Some(json!({
            "refused": "no_criterion", "task": name, "number": number,
            "numbers": criterion_numbers(db, id.as_deref())?,
        })),
        Some(true) => {
            Some(json!({ "refused": "criterion_checked", "task": name, "number": number }))
        }
        Some(false) => None,
    })
}

/// The numbers of the task's Acceptance Criteria, in order.
fn criterion_numbers(db: &dyn Store, id: Option<&str>) -> rusqlite::Result<Vec<i64>> {
    db.query_map(
        "SELECT n FROM task_acceptance_criteria WHERE task_id = ?1 AND n IS NOT NULL ORDER BY n",
        bound![id.map(str::to_owned)],
        |row| row.get(0),
    )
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

/// Whether `subject` is `starpulse.<board>.<entity>.<id>.<event>` of an entity whose latest event can be read, or a
/// pull request's `starpulse.<board>.pr.<n>.checks.<state>`.
pub(crate) fn readable(subject: &str) -> bool {
    let parts: Vec<&str> = subject.split('.').collect();
    if !matches!(parts.len(), 5 | 6)
        || parts[0] != "starpulse"
        || !["alert", "deploy", "job", "pr"].contains(&parts[2])
        || parts.iter().any(|part| part.is_empty())
    {
        return false;
    }
    if parts[2] != "pr" {
        return parts.len() == 5;
    }
    parts[3].chars().all(char::is_numeric) && (parts.len() == 5 || parts[4] == "checks")
}

/// `subject` as a wait on it is matched.
pub(crate) fn subject_key(subject: &str) -> String {
    let mut parts: Vec<String> = subject.split('.').map(str::to_owned).collect();
    if parts.len() == 5 && parts[2] == "alert" {
        parts[3] = wait_key("alert", &parts[3]);
    }
    parts.join(".")
}

/// Whether the readable `subject` is an alert rule's firing.
pub(crate) fn is_firing(subject: &str) -> bool {
    let parts: Vec<&str> = subject.split('.').collect();
    parts[2] == "alert" && parts[4] == "firing"
}

/// Whether `entity` has recorded an event of the run a subject spells `run`; the events store the name untokenized.
fn recorded(db: &dyn Store, entity: &str, run: &str) -> rusqlite::Result<bool> {
    let sought = wait_key(entity, run);
    let runs = db.query_map(
        "SELECT run FROM machine_events WHERE machine_id = (SELECT id FROM machines WHERE name = ?1) \
         AND run IS NOT NULL GROUP BY run ORDER BY max(seq) DESC",
        bound![entity],
        |row| row.get::<String>(0),
    )?;
    if runs
        .iter()
        .any(|name| wait_key(entity, &token(name)) == sought)
    {
        return Ok(true);
    }
    db.query_row(
        "SELECT EXISTS (SELECT 1 FROM machine_events WHERE machine_id = (SELECT id FROM machines WHERE name = ?1) \
         AND run = ?2)",
        bound![entity, run],
        |row| row.get(0),
    )
}

/// Why a wait on the readable `subject` of a board other than `board`, the one the bridge publishes under, never
/// releases.
pub(crate) fn elsewhere(board: &str, subject: &str) -> Option<String> {
    let mut parts = subject.splitn(3, '.').skip(1);
    let (named, rest) = (parts.next()?, parts.next()?);
    if named == board {
        return None;
    }
    let published = match rest.rsplit_once('.') {
        Some((job, event)) if rest.starts_with("job.") => {
            let stem = format!("starpulse.{board}.{job}.");
            JOB_ENDS
                .iter()
                .find(|end| end.eq_ignore_ascii_case(event))
                .map_or_else(|| job_ends(&stem), |end| format!("{stem}{end}"))
        }
        _ => format!("starpulse.{board}.{rest}"),
    };
    Some(format!(
        "the bridge publishes under the board {board}, so {subject} never fires; it publishes {published}"
    ))
}

/// Both subjects a run's end is published on, `stem` the subject up to its event.
fn job_ends(stem: &str) -> String {
    JOB_ENDS.map(|end| format!("{stem}{end}")).join(" or ")
}

/// Why a wait on the readable `subject` (`starpulse.<board>.<entity>.<run>.<event>`) may never release.
fn never_fires(db: &dyn Store, subject: &str) -> rusqlite::Result<Option<String>> {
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
        // the bridge publishes the bare number and a wait matches it as text
        if run.starts_with('0') {
            return Ok(Some(format!(
                "pull requests are published without leading zeros, so {subject} never fires"
            )));
        }
        // a subject names no repository, so two that hold the number leave no row the one it means
        let held: i64 = db.query_row(
            "SELECT count(*) FROM (SELECT 1 FROM pull_requests WHERE number = CAST(?1 AS INTEGER) LIMIT 2)",
            bound![run],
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
        let stem = &subject[..subject.len() - event.len()];
        return Ok(Some(format!(
            "job {run} ends as {}, so {subject} never fires",
            job_ends(stem)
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
