//! The board as the store holds it, read on one connection: what a rule looks up beside the record it judges, and a
//! task's row drawn as the record a write changes.

use std::cell::RefCell;
use std::collections::HashMap;
use std::sync::LazyLock;

use rusqlite::{Connection, OptionalExtension, Row, params, params_from_iter};
use serde_json::{Map, Value, json};

use crate::guard::Config;
use crate::pattern::Pattern;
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

/// Whether a task row is archived: it holds a final state, or, on a Board that declares none, it has an archive time and
/// is not Done.
pub const ARCHIVED: &str = "(EXISTS (SELECT 1 FROM machine_states s WHERE s.id = t.state_id AND s.role = 'final') OR \
    (t.archived_on IS NOT NULL AND NOT EXISTS (SELECT 1 FROM machine_states s WHERE s.id = t.state_id AND s.role = 'done') \
    AND NOT EXISTS (SELECT 1 FROM machine_states s JOIN machines m ON m.id = s.machine_id \
    WHERE m.name = 'board' AND s.role = 'final')))";
pub const DEPENDENCIES: &str = "(SELECT json_group_array(target.\"key\" ORDER BY d.n) FROM task_waits d \
    JOIN tasks target ON target.id = d.depends_on_task_id WHERE d.task_id = t.id)";
/// The `TASK-N#K` criteria a task row waits for, each `K` the number its criterion has now.
const DEPENDENCY_NEEDS: &str = "(SELECT json_group_array(target.\"key\" || '#' || c.n ORDER BY d.n, c.n) \
    FROM task_waits d JOIN tasks target ON target.id = d.depends_on_task_id \
    JOIN task_wait_criteria w ON w.task_wait_id = d.id JOIN task_criteria c ON c.id = w.task_criterion_id \
    WHERE d.task_id = t.id)";
/// A task row's Start Criteria: the column's entries, which are no wait, with each wait's entry of `task_waits` back at
/// its place. The Python reads (`readmodel/queries.py`) run the same SQL.
const START_CRITERIA: &str = "CASE WHEN NOT EXISTS (SELECT 1 FROM task_waits w WHERE w.task_id = t.id \
    AND w.depends_on_task_id IS NULL) THEN t.start_criteria ELSE \
    (SELECT json_group_array(json(entry) ORDER BY slot, kept, n) FROM (\
    SELECT w.entry AS entry, w.n - row_number() OVER (ORDER BY w.n) + 1 AS slot, 0 AS kept, w.n AS n \
    FROM task_waits w WHERE w.task_id = t.id AND w.depends_on_task_id IS NULL UNION ALL \
    SELECT value, row_number() OVER (ORDER BY key) - 1, 1, key FROM json_each(t.start_criteria))) END";

/// The UUID of the row `task` names: by its key or UUID, then by an alias, then by its key in any case.
pub fn found(db: &Connection, task: &str) -> rusqlite::Result<Option<String>> {
    for query in [
        "SELECT id FROM tasks WHERE \"key\" = ?1 OR id = ?1",
        "SELECT t.id FROM tasks t, json_each(t.aliases) a WHERE t.aliases != '[]' AND lower(a.value) = lower(?1)",
        "SELECT id FROM tasks WHERE lower(\"key\") = lower(?1)",
    ] {
        let row = db.query_row(query, [task], |row| row.get(0)).optional()?;
        if row.is_some() {
            return Ok(row);
        }
    }
    Ok(None)
}

/// Whether the row `task` names is archived, which no write is made over until it is restored.
pub(crate) fn archived(db: &Connection, task: &str) -> rusqlite::Result<bool> {
    let Some(id) = found(db, task)? else {
        return Ok(false);
    };
    let query = format!("SELECT {ARCHIVED} FROM tasks t WHERE t.id = ?1");
    db.query_row(&query, [id], |row| row.get(0))
}

/// The version of the row `task` names, none when there is no such row.
pub fn version(db: &Connection, task: &str) -> rusqlite::Result<Option<i64>> {
    let Some(id) = found(db, task)? else {
        return Ok(None);
    };
    db.query_row("SELECT version FROM tasks WHERE id = ?1", [id], |row| {
        row.get(0)
    })
    .optional()
}

fn json_column(row: &Row, name: &str) -> rusqlite::Result<Value> {
    let text: Option<String> = row.get(name)?;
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

/// The record of the row `task` names, by the field names a write changes it by; none when there is no such row.
pub fn drawn(
    db: &Connection,
    config: &Config,
    task: &str,
) -> rusqlite::Result<Option<Map<String, Value>>> {
    let Some(id) = found(db, task)? else {
        return Ok(None);
    };
    let query = format!(
        "SELECT t.*, {DEPENDENCIES} AS dependency_keys, {DEPENDENCY_NEEDS} AS dependency_needs, \
         {START_CRITERIA} AS criteria_and_waits, \
         (SELECT s.key FROM machine_states s WHERE s.id = t.state_id) AS state_key, \
         (SELECT s.label FROM machine_states s WHERE s.id = t.state_id) AS state_label, \
         (SELECT m.key FROM milestones m WHERE m.id = t.milestone_id) AS milestone \
         FROM tasks t WHERE t.id = ?1"
    );
    let mut record = db.query_row(&query, [&id], |row| {
        let mut record = Map::new();
        for (field, column) in [
            ("id", "key"),
            ("uuid", "id"),
            ("title", "title"),
            ("type", "type"),
            ("priority", "priority"),
            ("impact", "impact"),
            ("urgency", "urgency"),
            ("tier", "tier"),
            ("kind", "kind"),
            ("model", "model"),
            ("effort", "effort"),
            ("milestone", "milestone"),
            ("source", "source"),
            ("follows", "follows"),
            ("causedBy", "caused_by"),
            ("adrNeeded", "adr_needed"),
            ("duplicateSearch", "duplicate_search"),
            ("duplicateResolution", "duplicate_resolution"),
            ("assignee", "assignee"),
            ("createdBy", "created_by"),
            ("description", "description"),
            ("plan", "plan"),
            ("notes", "notes"),
            ("finalSummary", "final_summary"),
        ] {
            let value: Option<String> = row.get(column)?;
            record.insert(field.to_owned(), Value::from(value.unwrap_or_default()));
        }
        let size: Option<i64> = row.get("size")?;
        record.insert("size".to_owned(), json!(size));
        let state: Option<String> = row.get("state_key")?;
        let label: Option<String> = row.get("state_label")?;
        let status = state
            .and_then(|state| config.statuses.get(&state).cloned())
            .or(label)
            .unwrap_or_default();
        record.insert("status".to_owned(), Value::from(status));
        for (field, column) in [
            ("labels", "labels"),
            ("references", "references"),
            ("documentation", "documentation"),
            ("modifiedFiles", "modified_files"),
            ("dependencyNeeds", "dependency_needs"),
            ("dependencies", "dependency_keys"),
            ("aliases", "aliases"),
            ("actorMemory", "actor_memory"),
            ("startCriteria", "criteria_and_waits"),
            ("ask", "ask"),
            ("stuck", "stuck"),
            ("frozen", "frozen"),
        ] {
            record.insert(field.to_owned(), json_column(row, column)?);
        }
        Ok(record)
    })?;
    if let Some(Value::Array(links)) = record.get_mut("documentation") {
        let named = links.iter().filter_map(Value::as_str).map(upcast);
        *links = deduplicated(named).into_iter().map(Value::from).collect();
    }
    let marks: String = db.query_row(
        "SELECT json_group_object(target.\"key\", json_object('kind', d.dependency_kind, 'source', d.source)) \
         FROM task_waits d JOIN tasks target ON target.id = d.depends_on_task_id \
         WHERE d.task_id = ?1 AND d.dependency_kind != 'task'",
        [&id],
        |row| row.get(0),
    )?;
    record.insert(
        "dependencyKinds".to_owned(),
        serde_json::from_str(&marks).unwrap_or_default(),
    );
    let mut criteria = db.prepare(
        "SELECT n, text, checked, proof, machine, event FROM task_criteria WHERE task_id = ?1 AND kind = 'ac' ORDER BY n",
    )?;
    let criteria = criteria
        .query_map([&id], |row| {
            Ok(json!({
                "n": row.get::<_, i64>(0)?,
                "text": row.get::<_, String>(1)?,
                "checked": row.get::<_, bool>(2)?,
                "proof": row.get::<_, String>(3)?,
                "machine": row.get::<_, String>(4)?,
                "event": row.get::<_, String>(5)?,
            }))
        })?
        .collect::<rusqlite::Result<Vec<_>>>()?;
    record.insert("acceptanceCriteria".to_owned(), Value::from(criteria));
    let mut comments =
        db.prepare("SELECT text FROM task_comments WHERE task_id = ?1 ORDER BY n")?;
    let comments = comments
        .query_map([&id], |row| row.get::<_, String>(0))?
        .collect::<rusqlite::Result<Vec<_>>>()?;
    record.insert("comments".to_owned(), Value::from(comments));
    Ok(Some(record))
}

/// What a rule reads beside its record. A read that fails answers as if it found nothing and keeps the error, which the
/// judgement raises once it is done.
pub struct Stored<'a> {
    pub db: &'a Connection,
    pub config: &'a Config,
    /// The forge's conflict verdict of each `repo#number` the caller asked for, a read that leaves the store.
    pub conflicts: &'a HashMap<String, String>,
    pub failed: RefCell<Option<rusqlite::Error>>,
}

impl Stored<'_> {
    fn read<T: Default>(&self, read: impl FnOnce(&Connection) -> rusqlite::Result<T>) -> T {
        read(self.db).unwrap_or_else(|error| {
            self.failed.borrow_mut().get_or_insert(error);
            T::default()
        })
    }
}

/// The two text columns of each row of `query`.
fn texts(
    db: &Connection,
    query: &str,
    bound: impl rusqlite::Params,
) -> rusqlite::Result<Vec<(String, String)>> {
    let mut statement = db.prepare(query)?;
    let rows = statement.query_map(bound, |row| {
        Ok((
            row.get(0)?,
            row.get::<_, Option<String>>(1)?.unwrap_or_default(),
        ))
    })?;
    rows.collect()
}

impl Board for Stored<'_> {
    fn state_of(&self, task: &str) -> Option<String> {
        self.read(|db| {
            let Some(id) = found(db, task)? else {
                return Ok(None);
            };
            db.query_row(
                "SELECT s.key FROM tasks t JOIN machine_states s ON s.id = t.state_id WHERE t.id = ?1",
                [id],
                |row| row.get(0),
            )
            .optional()
        })
    }

    fn key_of(&self, name: &str) -> String {
        self.config.key_of(name)
    }

    fn archived(&self, task: &str) -> bool {
        self.read(|db| archived(db, task))
    }

    fn holders(&self, field: &str, value: &str) -> Vec<String> {
        let column = match field {
            "labels" | "kind" | "size" | "source" | "type" | "title" | "follows" | "assignee"
            | "references" | "documentation" | "priority" | "impact" | "urgency" | "tier"
            | "model" | "effort" => format!("t.\"{field}\""),
            "dependencies" => DEPENDENCIES.to_owned(),
            _ => {
                return self.read(|_| {
                    Err(rusqlite::Error::InvalidColumnName(format!(
                        "no rule reads the open tasks' {field}"
                    )))
                });
            }
        };
        let listed = matches!(
            field,
            "labels" | "references" | "documentation" | "dependencies"
        );
        let each = if listed {
            format!("SELECT 1 FROM json_each({column}) WHERE trim(value) = ?2")
        } else {
            format!("SELECT 1 WHERE trim(CAST({column} AS TEXT)) = ?2")
        };
        // the open tasks: unarchived and outside the done state
        let query = format!(
            "SELECT t.\"key\", '' FROM tasks t WHERE t.archived_on IS NULL AND t.state_id IS NOT \
             (SELECT s.id FROM machine_states s JOIN machines m ON m.id = s.machine_id \
             WHERE m.name = 'board' AND s.key = ?1) AND EXISTS ({each}) ORDER BY t.\"key\""
        );
        let done = self.config.done.as_deref().unwrap_or_default();
        let held = self.read(|db| texts(db, &query, params![done, value]));
        held.into_iter().map(|(task, _)| task).collect()
    }

    fn dependencies_of(&self, ids: &[String]) -> HashMap<String, Vec<String>> {
        let wanted: Vec<String> = ids
            .iter()
            .flat_map(|id| [id.clone(), id.to_uppercase()])
            .collect();
        let query = format!(
            "SELECT t.\"key\", {DEPENDENCIES} FROM tasks t WHERE t.\"key\" IN (SELECT value FROM json_each(?1))"
        );
        let wanted = Value::from(wanted).to_string();
        let held = self.read(|db| texts(db, &query, [wanted]));
        held.into_iter()
            .map(|(task, on)| (task, serde_json::from_str(&on).unwrap_or_default()))
            .collect()
    }

    fn matrix(&self) -> &Value {
        &self.config.matrix
    }

    fn linked(&self, uuid: &str) -> Vec<(String, String, i64)> {
        let links = self.read(|db| {
            texts(
                db,
                "SELECT role, ref FROM task_links WHERE task_id = ?1 AND role IN ('delivers', 'cites') ORDER BY at",
                [uuid],
            )
        });
        links
            .into_iter()
            .filter_map(|(role, named)| {
                if CHANGE.found(&named).ok()?.is_empty() {
                    return None;
                }
                let mut parts = named.splitn(3, ':').nth(2)?.rsplitn(2, ':');
                let number = parts.next()?.parse().ok()?;
                Some((role, parts.next()?.to_owned(), number))
            })
            .collect()
    }

    fn pull_of(&self, repo: &str, number: i64) -> Option<Value> {
        let stored: Option<String> = self.read(|db| {
            let query = "SELECT verdict FROM pull_requests WHERE repo = ?1 AND number = ?2";
            let found = db.query_row(
                query,
                params_from_iter([&repo as &dyn rusqlite::ToSql, &number]),
                |row| row.get::<_, Option<String>>(0),
            );
            found.optional().map(Option::flatten)
        });
        let verdict: Value = serde_json::from_str(&stored?).ok()?;
        if verdict.is_null() {
            return None;
        }
        let mut pull = Map::new();
        pull.insert("number".to_owned(), json!(number));
        for key in ["state", "draft", "checks", "settled", "conflict"] {
            pull.insert(key.to_owned(), verdict[key].clone());
        }
        if pull["state"] == "open"
            && pull["conflict"] == "unknown"
            && let Some(conflict) = self.conflicts.get(&format!("{repo}#{number}"))
        {
            pull.insert("conflict".to_owned(), json!(conflict));
        }
        pull.insert("threads".to_owned(), verdict["unresolved"].clone());
        Some(Value::Object(pull))
    }

    fn trail_of(&self, machine: &str, task: &str) -> Vec<Value> {
        if task.is_empty() {
            return Vec::new();
        }
        let query = "SELECT coalesce((SELECT s.key FROM machine_states s WHERE s.id = e.state_id), ''), e.event \
            FROM machine_events e WHERE e.task_id = coalesce((SELECT id FROM tasks WHERE \"key\" = ?1), ?1) \
            AND e.machine_id = (SELECT id FROM machines WHERE name = ?2) ORDER BY e.occurred_on, e.seq";
        let steps = self.read(|db| texts(db, query, [task, machine]));
        steps
            .into_iter()
            .map(|(state, event)| json!({ "state": state, "event": event }))
            .collect()
    }
}
