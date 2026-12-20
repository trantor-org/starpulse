//! A task's links to pull requests and the other things a ref names: the twin of `board/adapters/task_links.py`. A link
//! is its own version: one already stored is answered as it is, and one already removed as none, so no write is lost.

use rusqlite::{OptionalExtension, Transaction, params};
use serde::Deserialize;
use serde_json::{Value, json};
use uuid::Uuid;

use crate::runs::stored;
use crate::writes::Stop;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Put {
    task: String,
    role: String,
    #[serde(rename = "ref")]
    reference: String,
    requested_by: String,
    at: f64,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Remove {
    task: String,
    role: String,
    #[serde(rename = "ref")]
    reference: String,
}

/// The `requested_by` and `at` of the link as stored.
fn held(
    transaction: &Transaction,
    task: &str,
    role: &str,
    reference: &str,
) -> rusqlite::Result<Option<(String, String)>> {
    transaction
        .prepare_cached(
            "SELECT requested_by, at FROM task_links WHERE task_id = ?1 AND role = ?2 AND ref = ?3",
        )?
        .query_row(params![task, role, reference], |row| {
            Ok((row.get(0)?, row.get(1)?))
        })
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
pub(crate) fn put(transaction: &Transaction, link: &Put) -> Result<Value, Stop> {
    if let Some((requested_by, at)) = held(transaction, &link.task, &link.role, &link.reference)? {
        return Ok(json!({ "written": false, "requested_by": requested_by, "at": at }));
    }
    if link.role == "delivers" {
        let other: Option<String> = transaction
            .prepare_cached("SELECT task_id FROM task_links WHERE ref = ?1 AND role = 'delivers'")?
            .query_row([&link.reference], |row| row.get(0))
            .optional()?;
        if let Some(other) = other {
            return Ok(json!({ "elsewhere": other }));
        }
    }
    let at = stored(transaction, link.at)?;
    let (repo, number) = named(&link.reference).unzip();
    transaction
        .prepare_cached(
            "INSERT INTO task_links (id, task_id, role, ref, requested_by, at, pull_request_id) \
             VALUES (?1, ?2, ?3, ?4, ?5, ?6, (SELECT id FROM pull_requests WHERE repo = ?7 AND number = ?8))",
        )?
        .execute(params![
            Uuid::now_v7().to_string(),
            link.task,
            link.role,
            link.reference,
            link.requested_by,
            at,
            repo,
            number
        ])?;
    Ok(json!({ "written": true, "requested_by": link.requested_by, "at": at }))
}

/// Remove the link and answer `{removed, requested_by, at}` of it as it was.
pub(crate) fn remove(transaction: &Transaction, link: &Remove) -> Result<Value, Stop> {
    let Some((requested_by, at)) = held(transaction, &link.task, &link.role, &link.reference)?
    else {
        return Ok(json!({ "removed": false }));
    };
    transaction
        .prepare_cached("DELETE FROM task_links WHERE task_id = ?1 AND role = ?2 AND ref = ?3")?
        .execute(params![link.task, link.role, link.reference])?;
    Ok(json!({ "removed": true, "requested_by": requested_by, "at": at }))
}
