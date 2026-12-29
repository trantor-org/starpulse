//! A pull request's save and a card's pull requests. A save keeps the row of the pull store and the forge adapter's
//! working values together, points the links naming it at the row, and queues the change for the drain; a record the
//! store holds as it is writes and announces nothing. Python judges a save it writes itself through the same rules.

use rusqlite::{OptionalExtension, Transaction, params};
use serde::{Deserialize, Serialize};
use serde_json::{Map, Value, json};
use starpulse_engine::pull_values::{
    check_result, check_state, checks_verdict, conflict, proposal_state,
};
use starpulse_engine::{Stop, from_text, outbox, to_text};
use uuid::Uuid;

/// The working values a record always holds, and those one saved before they were kept may lack, as the adapter names
/// them; `said` is kept under `verdict`.
const FIELDS: [&str; 11] = [
    "isDraft",
    "mergeable",
    "baseRefName",
    "headRefOid",
    "body",
    "checks",
    "requiredChecks",
    "threads",
    "mergedAt",
    "mergeSha",
    "fetchedAt",
];
const LATER: [&str; 6] = [
    "headRefName",
    "unresolvedThreads",
    "title",
    "rollup",
    "said",
    "mergedByBot",
];

/// One pull request as the adapter reads it: its `fields` are every name of `FIELDS` and `LATER`, and `detail` its changed
/// files and CI trail, or null.
#[derive(Deserialize, Serialize, Clone)]
#[serde(deny_unknown_fields)]
pub struct Pull {
    repo: String,
    number: i64,
    state: String,
    #[serde(rename = "updatedAt")]
    updated_at: String,
    fields: Map<String, Value>,
    detail: Value,
}

/// What a stored pull request holds.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Held {
    state: String,
    updated_on: String,
    verdict: Value,
    fields: Map<String, Value>,
    detail: Value,
}

/// Save `pulls` and answer the `[repo, number]` of each the store did not hold as it was sent.
///
/// # Errors
///
/// Fails on a record that names no working value, or when the store refuses a row.
pub fn save(transaction: &Transaction, pulls: &[Pull]) -> Result<Value, Stop> {
    let mut allowed = Vec::new();
    for pull in pulls {
        if let Some(pull) = admitted(pull, held(transaction, &pull.repo, pull.number)?.as_ref())? {
            allowed.push(pull);
        }
    }
    let mut changed = Vec::new();
    for pull in allowed {
        if !unchanged(&pull, held(transaction, &pull.repo, pull.number)?.as_ref())? {
            changed.push(pull);
        }
    }
    let keys: Vec<Value> = changed
        .iter()
        .map(|pull| json!([pull.repo, pull.number]))
        .collect();
    if changed.is_empty() {
        return Ok(Value::Array(keys));
    }
    for pull in &changed {
        write(transaction, pull)?;
    }
    for pull in &changed {
        attach(transaction, &pull.repo, pull.number)?;
    }
    let id = format!("pulls:changes:{}", Uuid::now_v7().simple());
    outbox::queue(transaction, "pulls:changes", &id, &json!({ "pulls": keys }))?;
    Ok(Value::Array(keys))
}

/// Set the pull requests each task's row holds (`prs`, by task key), moving each row to the next `seq`, which the
/// followers of the rows publish it from.
///
/// # Errors
///
/// Fails when the store refuses a row.
pub fn store_cards(transaction: &Transaction, prs: &Map<String, Value>) -> Result<(), Stop> {
    let mut update = transaction.prepare_cached(
        "UPDATE tasks SET prs = ?1, seq = (SELECT max(seq) FROM tasks) + 1 WHERE key = ?2",
    )?;
    for (task, found) in prs {
        update.execute(params![to_text(found), task])?;
    }
    Ok(())
}

fn field<'f>(fields: &'f Map<String, Value>, name: &str) -> &'f Value {
    fields.get(name).unwrap_or(&Value::Null)
}

fn number(value: &Value) -> f64 {
    value.as_f64().unwrap_or(0.0)
}

fn text<'v>(value: &'v Value, key: &str) -> Option<&'v str> {
    value.get(key).and_then(Value::as_str)
}

fn held(transaction: &Transaction, repo: &str, number: i64) -> Result<Option<Held>, Stop> {
    Ok(transaction
        .prepare_cached(
            "SELECT p.state, p.updated_on, p.verdict, g.fields, g.detail FROM pull_requests AS p \
             JOIN github_pulls AS g ON g.pull_request_id = p.id WHERE p.repo = ?1 AND p.number = ?2",
        )?
        .query_row(params![repo, number], |row| {
            let verdict: Option<String> = row.get(2)?;
            let detail: Option<String> = row.get(4)?;
            Ok(Held {
                state: row.get(0)?,
                updated_on: row.get(1)?,
                verdict: verdict.map_or(Ok(Value::Null), |text| from_text(2, &text))?,
                fields: from_text(3, &row.get::<_, String>(3)?)?,
                detail: detail.map_or(Ok(Value::Null), |text| from_text(4, &text))?,
            })
        })
        .optional()?)
}

/// `pull` as it may be saved over `held`, none when it is numbered below 1, which no forge holds and every read of is
/// refused, or would undo a pull request's end: a merged record never changes state, a closed one reopens only for a
/// read no older than the close, a ready one goes back to draft only for a write no older than the ready event, and a
/// write older than the stored record of the same head keeps its required checks, read time and rollup.
///
/// # Errors
///
/// Fails on a record that names no working value.
pub fn admitted(pull: &Pull, held: Option<&Held>) -> Result<Option<Pull>, Stop> {
    for name in FIELDS.iter().chain(&LATER) {
        if !pull.fields.contains_key(*name) {
            return Err(Stop::Malformed(format!("a pull request names no {name}")));
        }
    }
    if pull.number < 1 {
        return Ok(None);
    }
    let mut row = pull.clone();
    if let Some(stored) = held
        && !guard(stored, &mut row)
    {
        return Ok(None);
    }
    let checks = checks_verdict(
        &row.state,
        field(&row.fields, "checks"),
        field(&row.fields, "headRefOid"),
        field(&row.fields, "rollup"),
        field(&row.fields, "requiredChecks"),
    );
    row.fields.insert("checks".to_owned(), checks);
    Ok(Some(row))
}

/// Whether `row` may be saved over `stored`, with the values it keeps of the stored record put in it.
fn guard(stored: &Held, row: &mut Pull) -> bool {
    let kept = &stored.fields;
    let fetched = kept.get("fetchedAt").map_or(0.0, number);
    if field(&row.fields, "said").is_null() {
        let said = kept.get("verdict").cloned().unwrap_or(Value::Null);
        row.fields.insert("said".to_owned(), said);
    }
    let rollup = kept.get("rollup").cloned().unwrap_or(Value::Null);
    let later = number(rollup.get("at").unwrap_or(&Value::Null));
    if field(&row.fields, "rollup").is_null()
        || later
            > number(
                field(&row.fields, "rollup")
                    .get("at")
                    .unwrap_or(&Value::Null),
            )
    {
        row.fields.insert("rollup".to_owned(), rollup);
    }
    let rolled = field(&row.fields, "rollup").clone();
    let head = field(&row.fields, "headRefOid").clone();
    let settled = |checks: &Value, fetched_at: f64| -> Value {
        let passed = text(&rolled, "state") == Some(check_state::PASSED)
            && rolled.get("sha").unwrap_or(&Value::Null) == &head
            && fetched_at < number(rolled.get("at").unwrap_or(&Value::Null));
        match checks {
            Value::Array(items) if passed => Value::Array(
                items
                    .iter()
                    .map(|check| match text(check, "result") {
                        Some(check_result::PENDING | "missing") => {
                            let mut check = check.clone();
                            check["result"] = json!(check_result::PASS);
                            check
                        }
                        _ => check.clone(),
                    })
                    .collect(),
            ),
            _ => checks.clone(),
        }
    };
    let read_at = number(field(&row.fields, "fetchedAt"));
    let required = settled(field(&row.fields, "requiredChecks"), read_at);
    row.fields.insert("requiredChecks".to_owned(), required);
    let draft = |fields: &Map<String, Value>| {
        fields
            .get("isDraft")
            .and_then(Value::as_bool)
            .unwrap_or(false)
    };
    match stored.state.as_str() {
        "MERGED" => return row.state == "MERGED",
        "OPEN" if !draft(kept) && draft(&row.fields) && read_at < fetched => return false,
        "CLOSED" if row.state == "OPEN" && read_at < fetched => return false,
        _ => {}
    }
    if kept.get("headRefOid").unwrap_or(&Value::Null) == &head && read_at < fetched {
        let required = settled(kept.get("requiredChecks").unwrap_or(&Value::Null), fetched);
        row.fields.insert("requiredChecks".to_owned(), required);
        let read = kept.get("fetchedAt").cloned().unwrap_or(Value::Null);
        row.fields.insert("fetchedAt".to_owned(), read);
    }
    true
}

/// The one checks status of a pull request: as stored once it is merged or closed; while open, the result of the
/// `pr-checks` rollup of its current head, `pending` with one of another head, and with none the stored checks' own
/// failure.
#[must_use]
pub fn checks_verdict(
    state: &str,
    checks: &Value,
    head: &Value,
    posted: &Value,
    required: &Value,
) -> Value {
    if state != "OPEN" {
        return checks.clone();
    }
    if matches!(head, Value::Null) || head.as_str() == Some("") {
        return json!(check_result::PENDING);
    }
    if posted.is_null() {
        let failing = required.as_array().is_some_and(|checks| {
            checks
                .iter()
                .any(|check| text(check, "result") == Some(check_result::FAILING))
        });
        return json!(if failing {
            check_result::FAILING
        } else {
            check_result::PENDING
        });
    }
    if posted.get("sha").unwrap_or(&Value::Null) != head {
        return json!(check_result::PENDING);
    }
    json!(match text(posted, "state") {
        Some(check_state::PASSED) => check_result::PASS,
        Some(check_state::FAILING) => check_result::FAILING,
        _ => check_result::PENDING,
    })
}

/// The verdict record of `pull`: the one its events projected (`said`), else the one its fields seed. A merge is final.
/// Who merged it is GitHub's fields' alone, and left out while nothing named them.
///
/// # Errors
///
/// Fails on a record whose state, thread count or draft flag does not read.
pub fn verdict(state: &str, fields: &Map<String, Value>) -> Result<Value, Stop> {
    let mut verdict = projected(state, fields)?;
    if let Some(by_bot) = field(fields, "mergedByBot").as_bool() {
        verdict["merged_by_bot"] = json!(by_bot);
    }
    Ok(verdict)
}

fn projected(state: &str, fields: &Map<String, Value>) -> Result<Value, Stop> {
    let said = field(fields, "said");
    if said.as_object().is_none_or(Map::is_empty) {
        return seeded(state, fields);
    }
    let branch = match text(said, "branch") {
        Some(branch) if !branch.is_empty() => json!(branch),
        _ => match field(fields, "headRefName") {
            Value::String(name) if !name.is_empty() => json!(name),
            _ => json!(""),
        },
    };
    let mut verdict = said.clone();
    if text(said, "state") != Some(proposal_state::MERGED) {
        verdict["state"] = json!(state.to_lowercase());
        verdict["draft"] = field(fields, "isDraft").clone();
        verdict["merged_at"] = field(fields, "mergedAt").clone();
        verdict["merge_commit"] = json!(text_or_blank(field(fields, "mergeSha")));
    }
    verdict["base"] = field(fields, "baseRefName").clone();
    verdict["branch"] = branch;
    Ok(verdict)
}

fn text_or_blank(value: &Value) -> &str {
    value.as_str().unwrap_or("")
}

/// The verdict of a record no event has judged yet: its checks are its head's rollup, and a failure is settled once no
/// required check is pending.
fn seeded(state: &str, fields: &Map<String, Value>) -> Result<Value, Stop> {
    let named = match state {
        "OPEN" => proposal_state::OPEN,
        "CLOSED" => proposal_state::CLOSED,
        "MERGED" => proposal_state::MERGED,
        other => return Err(Stop::Malformed(format!("a pull request is {other}"))),
    };
    let required = field(fields, "requiredChecks");
    let checks = match checks_verdict(
        state,
        field(fields, "checks"),
        field(fields, "headRefOid"),
        field(fields, "rollup"),
        required,
    )
    .as_str()
    {
        Some(check_result::PASS) => checks_verdict::PASSED,
        Some(check_result::FAILING) => checks_verdict::FAILED,
        _ => checks_verdict::PENDING,
    };
    let pending = required.as_array().is_some_and(|checks| {
        checks
            .iter()
            .any(|check| text(check, "result") == Some(check_result::PENDING))
    });
    let conflict = match field(fields, "mergeable").as_str() {
        Some("MERGEABLE") => conflict::MERGEABLE,
        Some("CONFLICTING") => conflict::CONFLICTED,
        _ => conflict::UNKNOWN,
    };
    let unresolved = field(fields, "threads");
    if !unresolved.is_i64() && !unresolved.is_u64() {
        return Err(Stop::Malformed(
            "a pull request's threads is no count".into(),
        ));
    }
    let draft = field(fields, "isDraft");
    if !draft.is_boolean() {
        return Err(Stop::Malformed(
            "a pull request's isDraft is no flag".into(),
        ));
    }
    let branch = match field(fields, "headRefName") {
        Value::String(name) => name.as_str(),
        _ => "",
    };
    Ok(json!({
        "state": named,
        "draft": draft,
        "head": field(fields, "headRefOid"),
        "branch": branch,
        "base": field(fields, "baseRefName"),
        "checks": checks,
        "settled": checks == checks_verdict::PASSED || (checks == checks_verdict::FAILED && !pending),
        "conflict": conflict,
        "unresolved": unresolved,
        "merge_commit": text_or_blank(field(fields, "mergeSha")),
        "merged_at": field(fields, "mergedAt"),
    }))
}

/// The values the adapter's row keeps: every field, the verdict the events said under `verdict`.
fn values(pull: &Pull) -> Map<String, Value> {
    let mut values = Map::new();
    for name in FIELDS.iter().chain(&LATER) {
        let key = if *name == "said" { "verdict" } else { name };
        values.insert((*key).to_owned(), field(&pull.fields, name).clone());
    }
    values
}

/// Whether two values are equal as Python compares the JSON they were read from: `1` is `1.0`.
fn equal(left: &Value, right: &Value) -> bool {
    match (left, right) {
        (Value::Number(left), Value::Number(right)) => left.as_f64() == right.as_f64(),
        (Value::Array(left), Value::Array(right)) => {
            left.len() == right.len() && left.iter().zip(right).all(|(a, b)| equal(a, b))
        }
        (Value::Object(left), Value::Object(right)) => {
            left.len() == right.len()
                && left
                    .iter()
                    .all(|(key, value)| right.get(key).is_some_and(|other| equal(value, other)))
        }
        _ => left == right,
    }
}

/// Whether `held` already is `pull`: a save of it would change nothing.
///
/// # Errors
///
/// Fails on a record no verdict reads from.
pub fn unchanged(pull: &Pull, held: Option<&Held>) -> Result<bool, Stop> {
    let Some(stored) = held else {
        return Ok(false);
    };
    Ok(stored.state == pull.state
        && stored.updated_on == pull.updated_at
        && equal(&stored.verdict, &verdict(&pull.state, &pull.fields)?)
        && equal(
            &Value::Object(stored.fields.clone()),
            &Value::Object(values(pull)),
        )
        && equal(&stored.detail, &pull.detail))
}

fn write(transaction: &Transaction, pull: &Pull) -> Result<(), Stop> {
    transaction
        .prepare_cached(
            "INSERT INTO pull_requests (id, repo, number, state, updated_on, verdict) \
             VALUES (?1, ?2, ?3, ?4, ?5, ?6) ON CONFLICT (repo, number) DO UPDATE SET \
             state = excluded.state, updated_on = excluded.updated_on, verdict = excluded.verdict",
        )?
        .execute(params![
            Uuid::now_v7().to_string(),
            pull.repo,
            pull.number,
            pull.state,
            pull.updated_at,
            to_text(&verdict(&pull.state, &pull.fields)?),
        ])?;
    let id: String = transaction
        .prepare_cached("SELECT id FROM pull_requests WHERE repo = ?1 AND number = ?2")?
        .query_row(params![pull.repo, pull.number], |row| row.get(0))?;
    transaction
        .prepare_cached(
            "INSERT INTO github_pulls (id, pull_request_id, fields, detail) VALUES (?1, ?2, ?3, ?4) \
             ON CONFLICT (pull_request_id) DO UPDATE SET fields = excluded.fields, detail = excluded.detail",
        )?
        .execute(params![
            Uuid::now_v7().to_string(),
            id,
            to_text(&values(pull)),
            to_text(&pull.detail)
        ])?;
    Ok(())
}

/// Point the links naming the pull request at its row.
fn attach(transaction: &Transaction, repo: &str, number: i64) -> Result<(), Stop> {
    transaction
        .prepare_cached(
            "UPDATE task_links SET pull_request_id = \
             (SELECT id FROM pull_requests WHERE repo = ?2 AND number = ?3) \
             WHERE ref = ?1 AND pull_request_id IS NULL",
        )?
        .execute(params![
            format!("change:github:{repo}:{number}"),
            repo,
            number
        ])?;
    Ok(())
}
