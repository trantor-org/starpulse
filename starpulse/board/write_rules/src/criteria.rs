//! A task's Start Criteria, `{id, kind, subject}` entries with an optional `gate`
//! (`start`, the default, or `stop`), as a write stores them.

use serde_json::{Map, Value, json};

use crate::refusal::{quoted, truthy};

use starpulse_contracts::task_values::criteria_kind::{
    CHECK, EVENT, OPERATOR_ANSWER, PAST_ANSWER, PUSHBACK,
};
use starpulse_contracts::task_values::gate;

fn text<'a>(entry: &'a Value, key: &str) -> &'a str {
    entry[key].as_str().unwrap_or_default()
}

fn scope(entry: &Value) -> (&str, &str) {
    let gate = entry["gate"].as_str().unwrap_or(gate::START);
    (text(entry, "kind"), gate)
}

fn unmet_answer(entry: &Value) -> bool {
    entry["kind"] == OPERATOR_ANSWER && !truthy(&entry["met"])
}

/// Whether the entry records an operator's answer, to the current ask or an earlier one.
fn answered(entry: &Value) -> bool {
    entry["kind"] == PAST_ANSWER || (entry["kind"] == OPERATOR_ANSWER && truthy(&entry["met"]))
}

/// The answered criterion a new ask replaces, as the `past_answer` record kept after it: a kind of its own, so no
/// reader of the current ask's answer meets an earlier one.
fn past(entry: &Value, number: usize) -> Value {
    let mut kept = entry.clone();
    kept["id"] = json!(format!("past-answer-{number}"));
    kept["kind"] = json!(PAST_ANSWER);
    kept
}

/// What a write stores over `held`. `entries` replace the held ones of their own kind and gate, `[]` the event waits;
/// an `ask` not already held unmet adds the unmet `operator_answer` criterion that replaces the earlier one, an answered
/// one being kept as a `past_answer`.
pub fn written(
    held: &[Value],
    entries: Option<&[Value]>,
    ask: Option<&Value>,
    now: f64,
) -> Result<Vec<Value>, String> {
    let mut replaced: Vec<(&str, &str)> = match entries {
        Some([]) => vec![(EVENT, gate::START)],
        Some(entries) => entries.iter().map(scope).collect(),
        None => Vec::new(),
    };
    replaced.retain(|(kind, _)| *kind != PUSHBACK);
    let entries = entries.unwrap_or_default();
    // only `meet_answer` records an answer: a write carries an answered entry exactly as held
    if entries
        .iter()
        .any(|each| answered(each) && !held.contains(each))
        || held
            .iter()
            .any(|was| answered(was) && replaced.contains(&scope(was)) && !entries.contains(was))
    {
        return Err(
            "only a recorded operator answer meets or changes an operator_answer criterion; send it and each past_answer as read"
                .to_owned(),
        );
    }
    let mut added: Vec<Value> = entries
        .iter()
        .filter(|each| each["kind"] != PUSHBACK)
        .cloned()
        .collect();
    added.extend(declared(held, entries, now)?);
    if let Some(ask) = ask.filter(|ask| truthy(ask))
        && !held
            .iter()
            .any(|each| unmet_answer(each) && &each["ask"] == ask)
    {
        added.retain(|each| each["kind"] != OPERATOR_ANSWER);
        let earlier = held
            .iter()
            .filter(|each| each["kind"] == PAST_ANSWER)
            .count();
        let replacing = held
            .iter()
            .filter(|each| each["kind"] == OPERATOR_ANSWER && truthy(&each["met"]));
        added.extend(
            replacing
                .zip(earlier + 1..)
                .map(|(each, number)| past(each, number)),
        );
        added.push(json!({
            "id": "operator-answer",
            "kind": OPERATOR_ANSWER,
            "gate": gate::START,
            "subject": ask["question"],
            "ask": ask,
            "met": false,
        }));
        replaced.push((OPERATOR_ANSWER, gate::START));
    }
    let mut stored: Vec<Value> = held
        .iter()
        .filter(|each| !replaced.contains(&scope(each)))
        .cloned()
        .collect();
    stored.extend(added);
    Ok(stored)
}

/// The pushbacks of `entries` not yet held, stamped `now`. A declaration is written once: none is changed or dropped.
fn declared(held: &[Value], entries: &[Value], now: f64) -> Result<Vec<Value>, String> {
    let mut new = Vec::new();
    for each in entries.iter().filter(|each| each["kind"] == PUSHBACK) {
        let was = held
            .iter()
            .rev()
            .find(|was| was["kind"] == PUSHBACK && was["id"] == each["id"]);
        match was {
            None => {
                let mut stamped = each.as_object().cloned().unwrap_or_default();
                stamped.insert("gate".to_owned(), json!(gate::STOP));
                stamped.insert("at".to_owned(), json!(now));
                new.push(Value::Object(stamped));
            }
            Some(was) => {
                if ["subject", "needsCommit"]
                    .iter()
                    .any(|key| each.get(key).unwrap_or(&Value::Null) != &was[key])
                {
                    let id = each["id"].as_str().map_or_else(String::new, str::to_owned);
                    return Err(format!(
                        "the declaration of {id} cannot change once written"
                    ));
                }
            }
        }
    }
    Ok(new)
}

/// One unmet `stop` criterion per stop condition, a `check` an agent judges.
#[must_use]
pub fn stop_entries(conditions: &[String]) -> Vec<Value> {
    conditions
        .iter()
        .enumerate()
        .map(|(at, text)| {
            let id = format!("stop-{}", at + 1);
            json!({ "id": id, "kind": CHECK, "gate": gate::STOP, "subject": text, "met": false })
        })
        .collect()
}

/// `entries` without the `stop` criteria `stop_entries` makes.
#[must_use]
pub fn cleared_stops(entries: &[Value]) -> Vec<Value> {
    entries
        .iter()
        .filter(|each| scope(each) != (CHECK, gate::STOP))
        .cloned()
        .collect()
}

/// The sign-off criterion the unanswered ask of `entries` names, none with no such ask.
#[must_use]
pub fn asked_sign_off(entries: &[Value]) -> Option<i64> {
    entries.iter().find(|each| unmet_answer(each))?["ask"]["signOff"].as_i64()
}

/// `entries` without the unmet `operator_answer` criterion: its ask was withdrawn, so no answer is owed.
#[must_use]
pub fn withdrawn(entries: &[Value]) -> Vec<Value> {
    entries
        .iter()
        .filter(|each| !unmet_answer(each))
        .cloned()
        .collect()
}

/// The session a citation names, when all of it is `harness:session#turn`: a clock time or a link names none.
fn cited_session(citation: &str) -> Option<&str> {
    let (harness, rest) = citation.split_once(':')?;
    let (session, turn) = rest.split_once('#')?;
    let named = |part: &str| {
        !part.is_empty()
            && part
                .chars()
                .all(|each| each.is_ascii_alphanumeric() || "-_.".contains(each))
    };
    [harness, session, turn]
        .into_iter()
        .all(named)
        .then_some(session)
}

/// Mark the unmet `operator_answer` criterion met by `answer`, its words, choice, recording session and the `harness`
/// that wrote it kept as fields.
pub fn meet_answer(
    held: &[Value],
    answer: &Map<String, Value>,
    harness: &str,
) -> Result<Vec<Value>, String> {
    let field = |key: &str| {
        answer
            .get(key)
            .ok_or_else(|| format!("an answer has no {}", quoted(key)))
    };
    let citation = field("citation")?.as_str().unwrap_or_default();
    let words = field("words")?;
    let choice = field("choice")?;
    let session = answer
        .get("writer")
        .and_then(Value::as_str)
        .filter(|writer| !writer.is_empty())
        .or_else(|| cited_session(citation))
        .unwrap_or_default();
    let line = format!(
        "Operator answer ({citation}): {}",
        words.as_str().unwrap_or_default()
    );
    Ok(held
        .iter()
        .map(|each| {
            let mut each = each.clone();
            if unmet_answer(&each)
                && let Some(entry) = each.as_object_mut()
            {
                entry.insert("met".to_owned(), json!(true));
                entry.insert("evidence".to_owned(), json!(line));
                entry.insert("session".to_owned(), json!(session));
                entry.insert("harness".to_owned(), json!(harness));
                entry.insert("words".to_owned(), words.clone());
                entry.insert("choice".to_owned(), choice.clone());
            }
            each
        })
        .collect())
}
