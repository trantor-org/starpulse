//! The board as the store holds it, read on one connection: what a rule looks up beside the record it judges, and a
//! task's row drawn as the record a write changes.

use std::cell::RefCell;
use std::collections::HashMap;
use std::sync::LazyLock;

use rusqlite::OptionalExtension;
use serde_json::{Map, Value, json};
use starpulse_engine::holder::CLAIMED;
use starpulse_engine::pull_values::{conflict, link_role, proposal_state, read_link_role};
use starpulse_engine::{Row, Store, Value as Sql, bound};

use crate::guard::Config;
use crate::pattern::Pattern;
use crate::refusal::truthy;
use crate::rules::Board;

static CHANGE: LazyLock<Pattern> = LazyLock::new(|| {
    Pattern::new(r"^change:[^:]+:([^:]+/[^:]+):(\d+)\Z").expect("a fixed pattern compiles")
});
static DOC_ID: LazyLock<Pattern> =
    LazyLock::new(|| Pattern::new(r"^doc-\d+(?!\S)").expect("a fixed pattern compiles"));
static BOARD_DOC: LazyLock<Pattern> = LazyLock::new(|| {
    Pattern::new(r"(?:^|/)board/(?:archive/)?docs/(?:[^/]+/)?doc-\d+(?: - [^/]*|\.[^/]*)?\Z")
        .expect("a fixed pattern compiles")
});

/// The ids of the ends a task is done in: every one but the final states that declare no role of their own.
macro_rules! resting {
    () => {
        concat!(
            "SELECT e.id FROM board_ends e JOIN machine_states s ON s.id = e.id WHERE s.role IS NOT '",
            starpulse_contracts::role!(final),
            "'"
        )
    };
}
/// The id of the Done state, the first resting end: where the work is done, as `StateRoles.done` finds it.
macro_rules! done {
    () => {
        concat!(resting!(), " ORDER BY e.rests DESC, e.position LIMIT 1")
    };
}
pub const RESTING_STATE_IDS: &str = resting!();
/// The ids of the Board states that end a task: each one the active version marks final or names in `rests`, whatever
/// its role. A state no active version declares ends none. Each activation stores them.
pub const END_STATE_IDS: &str = "SELECT id FROM board_ends";
/// Whether a task row is archived: it holds a final state, or, on a Board that declares none, it has an archive time and
/// is not Done.
pub const ARCHIVED: &str = concat!(
    "(EXISTS (SELECT 1 FROM machine_states s WHERE s.id = (SELECT state_id FROM task_lanes WHERE task_id = t.id) AND s.role = '",
    starpulse_contracts::role!(final),
    "') OR (t.archived_on IS NOT NULL AND NOT coalesce((SELECT state_id FROM task_lanes WHERE task_id = t.id) IN (",
    done!(),
    "), 0) AND NOT EXISTS (SELECT 1 FROM machine_states s JOIN machines m ON m.id = s.machine_id \
    WHERE m.name = 'board' AND s.role = '",
    starpulse_contracts::role!(final),
    "')))"
);
pub const DEPENDENCIES: &str = "(SELECT json_group_array(target.\"key\" ORDER BY d.n) FROM task_relations d \
    JOIN tasks target ON target.id = d.related_task_id WHERE d.task_id = t.id AND d.type = 'DEPENDS_ON_TASK')";
/// `pulls.ports.stored_pulls.DEFAULT_BASE`.
const DEFAULT_BASE: &str = "main";

/// The `TASK-N#K` criteria a task row waits for, each `K` the number its criterion has now.
const DEPENDENCY_NEEDS: &str = "(SELECT json_group_array(target.\"key\" || '#' || c.n ORDER BY d.n, c.n) \
    FROM task_relations d JOIN tasks target ON target.id = d.related_task_id \
    JOIN task_wait_criteria w ON w.task_wait_id = d.id JOIN task_acceptance_criteria c ON c.id = w.task_acceptance_criterion_id \
    WHERE d.task_id = t.id AND d.type = 'DEPENDS_ON_TASK')";
/// The rows holding a task's pushbacks, each a criterion with no number and its `PUSHBACK` proof.
macro_rules! pushbacks {
    () => {
        "task_acceptance_criteria c JOIN task_proofs p ON p.task_acceptance_criterion_id = c.id \
         WHERE c.task_id = t.id AND c.n IS NULL AND p.type = 'PUSHBACK'"
    };
}
/// A task row's waits and pushbacks, each an entry and its place in the Start Criteria. The criterion holds a
/// pushback's words and its proof whether it is met, which an entry that never said stays silent on.
macro_rules! apart {
    () => {
        concat!(
            "SELECT w.entry AS entry, w.n AS n FROM task_relations w \
             WHERE w.task_id = t.id AND w.type IN ('DEPENDS_ON_EVENT', 'DEPENDS_ON_MILESTONE') UNION ALL \
             SELECT CASE WHEN p.met OR json_type(p.entry, '$.met') IS NOT NULL \
             THEN json_set(json_set(p.entry, '$.subject', c.text), '$.met', \
             json(CASE WHEN p.met THEN 'true' ELSE 'false' END)) \
             ELSE json_set(p.entry, '$.subject', c.text) END, p.place FROM ",
            pushbacks!()
        )
    };
}
/// A task row's Start Criteria: the column's entries, with each one stored as a row back at its place. The Python reads
/// (`readmodel/queries.py`) run the same SQL.
const START_CRITERIA: &str = concat!(
    "CASE WHEN NOT EXISTS (SELECT 1 FROM task_relations w WHERE w.task_id = t.id \
     AND w.type IN ('DEPENDS_ON_EVENT', 'DEPENDS_ON_MILESTONE')) AND NOT EXISTS (SELECT 1 FROM ",
    pushbacks!(),
    ") THEN t.start_criteria ELSE (SELECT json_group_array(json(entry) ORDER BY slot, kept, n) FROM (\
     SELECT entry, n - row_number() OVER (ORDER BY n) + 1 AS slot, 0 AS kept, n FROM (",
    apart!(),
    ") UNION ALL SELECT value, row_number() OVER (ORDER BY key) - 1, 1, key FROM json_each(t.start_criteria))) END"
);
/// Each numbered criterion as a task's record draws it: `checked` when all its proofs are met, the rest its first
/// proof's. The Python reads (`readmodel/queries.py`) run the same SQL.
pub(crate) const CRITERION_ITEMS: &str = "(SELECT c.task_id, c.n, c.text, NOT EXISTS (SELECT 1 FROM task_proofs u \
    WHERE u.task_acceptance_criterion_id = c.id AND NOT u.met) AS checked, p.evidence, lower(replace(p.type, '_', '-')) AS proof, p.machine, \
    p.event FROM task_acceptance_criteria c JOIN task_proofs p \
    ON p.id = (SELECT id FROM task_proofs WHERE task_acceptance_criterion_id = c.id ORDER BY n LIMIT 1) \
    WHERE c.n IS NOT NULL)";

/// The UUID of the row `task` names: by its key or UUID, then by an alias, then by its key in any case.
pub fn found(db: &dyn Store, task: &str) -> rusqlite::Result<Option<String>> {
    for query in [
        "SELECT id FROM tasks WHERE \"key\" = ?1 OR id = ?1",
        "SELECT t.id FROM tasks t, json_each(t.aliases) a WHERE t.aliases != '[]' AND lower(a.value) = lower(?1)",
        "SELECT id FROM tasks WHERE lower(\"key\") = lower(?1)",
    ] {
        let row = db
            .query_row(query, bound![task], |row| row.get(0))
            .optional()?;
        if row.is_some() {
            return Ok(row);
        }
    }
    Ok(None)
}

/// Whether the row `task` names is archived, which no write is made over until it is restored.
pub(crate) fn archived(db: &dyn Store, task: &str) -> rusqlite::Result<bool> {
    let Some(id) = found(db, task)? else {
        return Ok(false);
    };
    let query = format!("SELECT {ARCHIVED} FROM tasks t WHERE t.id = ?1");
    db.query_row(&query, bound![id], |row| row.get(0))
}

/// The version of the row `task` names, none when there is no such row.
pub fn version(db: &dyn Store, task: &str) -> rusqlite::Result<Option<i64>> {
    let Some(id) = found(db, task)? else {
        return Ok(None);
    };
    db.query_row(
        "SELECT version FROM tasks WHERE id = ?1",
        bound![id],
        |row| row.get(0),
    )
    .optional()
}

fn json_column(row: &Row, at: usize) -> rusqlite::Result<Value> {
    let text: Option<String> = row.get(at)?;
    text.map_or(Ok(Value::Null), |text| {
        serde_json::from_str(&text).map_err(|error| {
            rusqlite::Error::FromSqlConversionFailure(
                0,
                rusqlite::types::Type::Text,
                Box::new(error),
            )
        })
    })
}

/// The board doc `entry` names as its id, else the link as stored.
fn upcast(entry: &str) -> String {
    let link = entry.trim();
    if let Ok(Some(found)) = DOC_ID.found(link).map(|found| found.first().copied()) {
        return found.to_owned();
    }
    let named = BOARD_DOC
        .found(link)
        .ok()
        .and_then(|found| found.first().copied());
    let id = named.and_then(|named| {
        let file = named.rsplit('/').next()?;
        let digits = file.strip_prefix("doc-")?;
        let length = digits
            .find(|letter: char| !letter.is_numeric())
            .unwrap_or(digits.len());
        Some(format!("doc-{}", &digits[..length]))
    });
    id.unwrap_or_else(|| entry.to_owned())
}

pub(crate) fn deduplicated<T: PartialEq>(items: impl Iterator<Item = T>) -> Vec<T> {
    let mut kept: Vec<T> = Vec::new();
    for item in items {
        if !kept.contains(&item) {
            kept.push(item);
        }
    }
    kept
}

/// The text fields of a drawn record, each with the column that holds it.
const RECORD_TEXTS: [(&str, &str); 21] = [
    ("id", "t.\"key\""),
    ("uuid", "t.id"),
    ("title", "t.title"),
    ("type", "t.\"type\""),
    ("priority", "t.priority"),
    ("impact", "t.impact"),
    ("urgency", "t.urgency"),
    ("tier", "t.tier"),
    ("kind", "t.kind"),
    ("model", "t.model"),
    ("effort", "t.effort"),
    (
        "milestone",
        "(SELECT m.key FROM milestones m WHERE m.id = t.milestone_id)",
    ),
    ("source", "t.source"),
    (
        "follows",
        "(SELECT r.related_task_id FROM task_relations r WHERE r.task_id = t.id AND r.type = 'FOLLOWS')",
    ),
    (
        "causedBy",
        "(SELECT r.related_task_id FROM task_relations r WHERE r.task_id = t.id AND r.type = 'CAUSED_BY')",
    ),
    ("assignee", CLAIMED),
    ("createdBy", "t.created_by"),
    ("description", "t.description"),
    ("plan", "t.plan"),
    ("notes", "t.notes"),
    ("finalSummary", "t.final_summary"),
];

/// The JSON fields of a drawn record, each with the column that holds it.
const RECORD_DOCUMENTS: [(&str, &str); 13] = [
    ("labels", "t.labels"),
    ("references", "t.\"references\""),
    ("documentation", "t.documentation"),
    ("modifiedFiles", "t.modified_files"),
    ("dependencyNeeds", DEPENDENCY_NEEDS),
    ("dependencies", DEPENDENCIES),
    ("aliases", "t.aliases"),
    ("actorMemory", "t.actor_memory"),
    ("startCriteria", START_CRITERIA),
    ("ask", "t.ask"),
    ("stuck", "t.stuck"),
    ("risks", "t.risks"),
    ("frozen", "t.frozen"),
];

/// The record of the row `task` names, by the field names a write changes it by; none when there is no such row.
pub fn drawn(
    db: &dyn Store,
    config: &Config,
    task: &str,
) -> rusqlite::Result<Option<Map<String, Value>>> {
    let Some(id) = found(db, task)? else {
        return Ok(None);
    };
    let columns: Vec<&str> = RECORD_TEXTS
        .iter()
        .chain(&RECORD_DOCUMENTS)
        .map(|(_, column)| *column)
        .collect();
    let query = format!(
        "SELECT {}, t.size, (SELECT s.key FROM machine_states s WHERE s.id = (SELECT state_id FROM task_lanes WHERE task_id = t.id)), \
         (SELECT s.label FROM machine_states s WHERE s.id = (SELECT state_id FROM task_lanes WHERE task_id = t.id)) FROM tasks t WHERE t.id = ?1",
        columns.join(", ")
    );
    let mut record = db.query_row(&query, bound![id], |row| {
        let mut record = Map::new();
        for (at, (field, _)) in RECORD_TEXTS.iter().enumerate() {
            let value: Option<String> = row.get(at)?;
            record.insert((*field).to_owned(), Value::from(value.unwrap_or_default()));
        }
        for (at, (field, _)) in (RECORD_TEXTS.len()..).zip(&RECORD_DOCUMENTS) {
            record.insert((*field).to_owned(), json_column(row, at)?);
        }
        let size: Option<i64> = row.get(columns.len())?;
        record.insert("size".to_owned(), json!(size));
        let state: Option<String> = row.get(columns.len() + 1)?;
        let label: Option<String> = row.get(columns.len() + 2)?;
        let status = state
            .and_then(|state| config.statuses.get(&state).cloned())
            .or(label)
            .unwrap_or_default();
        record.insert("status".to_owned(), Value::from(status));
        Ok(record)
    })?;
    if let Some(Value::Array(links)) = record.get_mut("documentation") {
        let named = links.iter().filter_map(Value::as_str).map(upcast);
        *links = deduplicated(named).into_iter().map(Value::from).collect();
    }
    let marks: String = db.query_row(
        "SELECT json_group_object(target.\"key\", json_object('kind', d.dependency_kind, 'source', d.source)) \
         FROM task_relations d JOIN tasks target ON target.id = d.related_task_id \
         WHERE d.task_id = ?1 AND d.type = 'DEPENDS_ON_TASK' AND d.dependency_kind != 'task'",
        bound![id],
        |row| row.get(0),
    )?;
    record.insert(
        "dependencyKinds".to_owned(),
        serde_json::from_str(&marks).unwrap_or_default(),
    );
    let criteria = db.query_map(
        &format!(
            "SELECT n, text, checked, proof, machine, event FROM {CRITERION_ITEMS} WHERE task_id = ?1 ORDER BY n"
        ),
        bound![id],
        |row| {
            Ok(json!({
                "n": row.get::<i64>(0)?,
                "text": row.get::<String>(1)?,
                "checked": row.get::<bool>(2)?,
                "proof": row.get::<String>(3)?,
                "machine": row.get::<String>(4)?,
                "event": row.get::<String>(5)?,
            }))
        },
    )?;
    record.insert("acceptanceCriteria".to_owned(), Value::from(criteria));
    let comments = db.query_map(
        "SELECT text FROM task_comments WHERE task_id = ?1 ORDER BY n",
        bound![id],
        |row| row.get::<String>(0),
    )?;
    record.insert("comments".to_owned(), Value::from(comments));
    Ok(Some(record))
}

/// What a rule reads beside its record. A read that fails answers as if it found nothing and keeps the error, which the
/// judgement raises once it is done.
pub struct Stored<'a> {
    pub db: &'a dyn Store,
    pub config: &'a Config,
    /// The forge's conflict verdict of each `repo#number` the caller asked for, a read that leaves the store.
    pub conflicts: &'a HashMap<String, String>,
    pub failed: RefCell<Option<rusqlite::Error>>,
}

impl Stored<'_> {
    fn read<T: Default>(&self, read: impl FnOnce(&dyn Store) -> rusqlite::Result<T>) -> T {
        read(self.db).unwrap_or_else(|error| {
            self.failed.borrow_mut().get_or_insert(error);
            T::default()
        })
    }

    /// Whether `verdict`'s merge is on the default branch: it merged into it, or into a branch that another merged pull
    /// request has since carried there, as `pulls.ports.stored_pulls.landed` judges it.
    fn landed(&self, repo: &str, verdict: &Value) -> bool {
        if verdict["state"] != proposal_state::MERGED || !truthy(&verdict["merged_at"]) {
            return false;
        }
        let Some(base) = verdict["base"].as_str() else {
            return false;
        };
        base == DEFAULT_BASE
            || self.read(|db| {
                let query = "SELECT 1 FROM pull_requests WHERE repo = ?1 AND json_extract(verdict, '$.state') = ?2 \
                    AND json_extract(verdict, '$.base') = ?3 AND json_extract(verdict, '$.branch') = ?4 LIMIT 1";
                let bound = bound![repo, proposal_state::MERGED, DEFAULT_BASE, base];
                let found = db.query_row(query, bound, |_| Ok(()));
                found.optional().map(|found| found.is_some())
            })
    }
}

/// The pull request links of the task `uuid`, as `(role, repository, number)`.
pub(crate) fn linked(db: &dyn Store, uuid: &str) -> rusqlite::Result<Vec<(String, String, i64)>> {
    let query = format!(
        "SELECT CASE WHEN l.role = '{cites}' AND EXISTS (SELECT 1 FROM task_links o JOIN tasks t ON t.id = o.task_id \
         WHERE o.ref = l.ref AND o.role = '{delivers}' AND t.archived_on IS NULL \
         AND NOT coalesce((SELECT state_id FROM task_lanes WHERE task_id = t.id) IN ({END_STATE_IDS}), 0)) THEN '{reference}' ELSE l.role END, l.ref \
         FROM task_links l WHERE l.task_id = ?1 AND l.role IN ('{delivers}', '{cites}') ORDER BY l.at",
        delivers = link_role::DELIVERS,
        cites = link_role::CITES,
        reference = read_link_role::REFERENCE
    );
    let links = texts(db, &query, bound![uuid])?;
    Ok(links
        .into_iter()
        .filter_map(|(role, named)| {
            if CHANGE.found(&named).ok()?.is_empty() {
                return None;
            }
            let mut parts = named.splitn(3, ':').nth(2)?.rsplitn(2, ':');
            let number = parts.next()?.parse().ok()?;
            Some((role, parts.next()?.to_owned(), number))
        })
        .collect())
}

/// The two text columns of each row of `query`.
fn texts(db: &dyn Store, query: &str, values: &[Sql]) -> rusqlite::Result<Vec<(String, String)>> {
    db.query_map(query, values, |row| {
        Ok((
            row.get(0)?,
            row.get::<Option<String>>(1)?.unwrap_or_default(),
        ))
    })
}

impl Board for Stored<'_> {
    fn state_of(&self, task: &str) -> Option<String> {
        self.read(|db| {
            let Some(id) = found(db, task)? else {
                return Ok(None);
            };
            db.query_row(
                "SELECT s.key FROM tasks t JOIN machine_states s ON s.id = (SELECT state_id FROM task_lanes WHERE task_id = t.id) WHERE t.id = ?1",
                bound![id],
                |row| row.get(0),
            )
            .optional()
        })
    }

    fn key_of(&self, name: &str) -> String {
        self.config.key_of(name)
    }

    fn listed(&self, field: &str) -> Vec<String> {
        let table = match field {
            "kind" => "task_kinds",
            _ => "task_types",
        };
        let query =
            format!("SELECT \"key\", '' FROM {table} WHERE retired = 0 ORDER BY position, \"key\"");
        let held = self.read(|db| texts(db, &query, bound![]));
        held.into_iter().map(|(key, _)| key).collect()
    }

    fn archived(&self, task: &str) -> bool {
        self.read(|db| archived(db, task))
    }

    fn holders(&self, field: &str, value: &str) -> Vec<String> {
        let holds = match field {
            // found from the waited task: a cycle walk asks this at each step, under the write lock, so it must not
            // build every open task's list
            "dependencies" => "t.id IN (SELECT d.task_id FROM task_relations d \
                 JOIN tasks target ON target.id = d.related_task_id \
                 WHERE d.type = 'DEPENDS_ON_TASK' AND target.\"key\" = ?2)"
                .to_owned(),
            "labels" | "references" | "documentation" => {
                format!("EXISTS (SELECT 1 FROM json_each(t.\"{field}\") WHERE trim(value) = ?2)")
            }
            // read from its index, not from every task's row: each create of a source asks, before its batch
            "source" => "t.id IN (SELECT id FROM tasks INDEXED BY ix_tasks_source \
                 WHERE trim(CAST(\"source\" AS TEXT)) = ?2)"
                .to_owned(),
            "kind" | "size" | "type" | "title" | "priority" | "impact" | "urgency" | "tier"
            | "model" | "effort" => {
                format!("trim(CAST(t.\"{field}\" AS TEXT)) = ?2")
            }
            "follows" => "t.id IN (SELECT task_id FROM task_relations \
                 WHERE type = 'FOLLOWS' AND related_task_id = ?2)"
                .to_owned(),
            "assignee" => format!("trim({CLAIMED}) = ?2"),
            _ => {
                return self.read(|_| {
                    Err(rusqlite::Error::InvalidColumnName(format!(
                        "no rule reads the open tasks' {field}"
                    )))
                });
            }
        };
        // the open tasks outside the done state
        let query = format!(
            "SELECT t.\"key\", '' FROM tasks t WHERE t.archived_on IS NULL \
             AND NOT coalesce((SELECT state_id FROM task_lanes WHERE task_id = t.id) IN ({END_STATE_IDS}), 0) AND (SELECT state_id FROM task_lanes WHERE task_id = t.id) IS NOT \
             (SELECT s.id FROM machine_states s JOIN machines m ON m.id = s.machine_id \
             WHERE m.name = 'board' AND s.key = ?1) AND {holds} ORDER BY t.\"key\""
        );
        let done = self.config.done.as_deref().unwrap_or_default();
        let held = self.read(|db| texts(db, &query, bound![done, value]));
        held.into_iter().map(|(task, _)| task).collect()
    }

    fn kind_of(&self, task: &str) -> Option<String> {
        let done = self.config.done.as_deref().unwrap_or_default();
        let query = format!(
            "SELECT trim(CAST(t.kind AS TEXT)), '' FROM tasks t WHERE t.archived_on IS NULL \
             AND NOT coalesce((SELECT state_id FROM task_lanes WHERE task_id = t.id) IN ({END_STATE_IDS}), 0) AND (SELECT state_id FROM task_lanes WHERE task_id = t.id) IS NOT \
             (SELECT s.id FROM machine_states s JOIN machines m ON m.id = s.machine_id \
             WHERE m.name = 'board' AND s.key = ?1) AND lower(t.\"key\") = lower(?2) AND t.kind IS NOT NULL"
        );
        let held = self.read(|db| texts(db, &query, bound![done, task]));
        held.into_iter().map(|(kind, _)| kind).next()
    }

    fn dependencies_of(&self, ids: &[String]) -> HashMap<String, Vec<String>> {
        let query = format!(
            "SELECT t.\"key\", {DEPENDENCIES} FROM tasks t \
             WHERE lower(t.\"key\") IN (SELECT lower(value) FROM json_each(?1))"
        );
        let wanted = Value::from(ids).to_string();
        let held = self.read(|db| texts(db, &query, bound![wanted]));
        held.into_iter()
            .map(|(task, on)| (task, serde_json::from_str(&on).unwrap_or_default()))
            .collect()
    }

    fn matrix(&self) -> &Value {
        &self.config.matrix
    }

    fn linked(&self, uuid: &str) -> Vec<(String, String, i64)> {
        self.read(|db| linked(db, uuid))
    }

    fn pull_of(&self, repo: &str, number: i64) -> Option<Value> {
        let stored: Option<String> = self.read(|db| {
            let query = "SELECT verdict FROM pull_requests WHERE repo = ?1 AND number = ?2";
            let found = db.query_row(query, bound![repo, number], |row| {
                row.get::<Option<String>>(0)
            });
            found.optional().map(Option::flatten)
        });
        let verdict: Value = serde_json::from_str(&stored?).ok()?;
        if verdict.is_null() {
            return None;
        }
        let mut pull = Map::new();
        pull.insert("number".to_owned(), json!(number));
        for key in ["state", "draft", "checks", "settled", "conflict", "branch"] {
            pull.insert(key.to_owned(), verdict[key].clone());
        }
        if pull["state"] == proposal_state::OPEN
            && pull["conflict"] == conflict::UNKNOWN
            && let Some(conflict) = self.conflicts.get(&format!("{repo}#{number}"))
        {
            pull.insert("conflict".to_owned(), json!(conflict));
        }
        pull.insert("threads".to_owned(), verdict["unresolved"].clone());
        pull.insert("landed".to_owned(), json!(self.landed(repo, &verdict)));
        Some(Value::Object(pull))
    }

    fn result_of(&self, uuid: &str, repo: &str, number: i64, name: &str) -> Option<String> {
        self.read(|db| {
            // the newest row decides: an earlier head's verdict never counts behind a newer one
            let query = "SELECT CASE WHEN c.head_sha = json_extract(p.verdict, '$.head') THEN c.verdict END \
                FROM check_results c JOIN pull_requests p ON p.id = c.pull_request_id \
                WHERE c.task_id = ?1 AND p.repo = ?2 AND p.number = ?3 AND c.name = ?4 \
                ORDER BY c.id DESC LIMIT 1";
            let found = db.query_row(query, bound![uuid, repo, number, name], |row| {
                row.get::<Option<String>>(0)
            });
            found.optional().map(Option::flatten)
        })
    }

    fn trail_of(&self, machine: &str, task: &str) -> Vec<Value> {
        if task.is_empty() {
            return Vec::new();
        }
        let query = "SELECT coalesce((SELECT s.key FROM machine_states s WHERE s.id = e.state_id), ''), e.event \
            FROM machine_events e WHERE e.task_id = coalesce((SELECT id FROM tasks WHERE \"key\" = ?1), ?1) \
            AND e.machine_id = (SELECT id FROM machines WHERE name = ?2) ORDER BY e.occurred_on, e.seq";
        let steps = self.read(|db| texts(db, query, bound![task, machine]));
        steps
            .into_iter()
            .map(|(state, event)| json!({ "state": state, "event": event }))
            .collect()
    }
}
