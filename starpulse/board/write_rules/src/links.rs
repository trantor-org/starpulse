//! A task's links to pull requests and the other things a ref names. A link is its own version: one already stored is
//! answered as it is, and one already removed as none, so no write is lost.

use rusqlite::OptionalExtension;
use serde::Deserialize;
use serde_json::{Value, json};
use uuid::Uuid;

use starpulse_engine::pull_values::link_role;
use starpulse_engine::time::stored;
use starpulse_engine::{Stop, Store, bound};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Put {
    task: String,
    role: String,
    #[serde(rename = "ref")]
    reference: String,
    requested_by: String,
    at: f64,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Remove {
    task: String,
    role: String,
    #[serde(rename = "ref")]
    reference: String,
}

/// The `requested_by` and `at` of the link as stored.
fn held(
    db: &dyn Store,
    task: &str,
    role: &str,
    reference: &str,
) -> rusqlite::Result<Option<(String, String)>> {
    db.query_row(
        "SELECT requested_by, at FROM task_links WHERE task_id = ?1 AND role = ?2 AND ref = ?3",
        bound![task, role, reference],
        |row| Ok((row.get(0)?, row.get(1)?)),
    )
    .optional()
}

/// The pull request a `change:github:<repo>:<number>` ref names, none for a ref naming none.
fn named(reference: &str) -> Option<(&str, i64)> {
    let (repo, number) = reference.strip_prefix("change:github:")?.rsplit_once(':')?;
    if number.is_empty() || !number.bytes().all(|byte| byte.is_ascii_digit()) {
        return None;
    }
    Some((repo, number.parse().ok()?))
}

/// Store `ref` as a `role` link of the task and answer `{written, requested_by, at}` of the link, or `{elsewhere}` with
/// the task that delivers a pull request this one asks to deliver.
pub fn put(db: &dyn Store, link: &Put) -> Result<Value, Stop> {
    if let Some((requested_by, at)) = held(db, &link.task, &link.role, &link.reference)? {
        return Ok(json!({ "written": false, "requested_by": requested_by, "at": at }));
    }
    if link.role == link_role::DELIVERS {
        // Spelled in the text, not bound, so the partial index on this role serves the read.
        let holder = format!(
            "SELECT task_id FROM task_links WHERE ref = ?1 AND role = '{}'",
            link_role::DELIVERS
        );
        let other: Option<String> = db
            .query_row(&holder, bound![link.reference.as_str()], |row| row.get(0))
            .optional()?;
        if let Some(other) = other {
            return Ok(json!({ "elsewhere": other }));
        }
    }
    let at = stored(db, link.at)?;
    let (repo, number) = named(&link.reference).unzip();
    db.execute(
        "INSERT INTO task_links (id, task_id, role, ref, requested_by, at, pull_request_id) \
         VALUES (?1, ?2, ?3, ?4, ?5, ?6, (SELECT id FROM pull_requests WHERE repo = ?7 AND number = ?8))",
        bound![
            Uuid::now_v7().to_string(),
            link.task.as_str(),
            link.role.as_str(),
            link.reference.as_str(),
            link.requested_by.as_str(),
            at.as_str(),
            repo.map(str::to_owned),
            number,
        ],
    )?;
    Ok(json!({ "written": true, "requested_by": link.requested_by, "at": at }))
}

/// Remove the link and answer `{removed, requested_by, at}` of it as it was.
pub fn remove(db: &dyn Store, link: &Remove) -> Result<Value, Stop> {
    let Some((requested_by, at)) = held(db, &link.task, &link.role, &link.reference)? else {
        return Ok(json!({ "removed": false }));
    };
    db.execute(
        "DELETE FROM task_links WHERE task_id = ?1 AND role = ?2 AND ref = ?3",
        bound![
            link.task.as_str(),
            link.role.as_str(),
            link.reference.as_str()
        ],
    )?;
    Ok(json!({ "removed": true, "requested_by": requested_by, "at": at }))
}
