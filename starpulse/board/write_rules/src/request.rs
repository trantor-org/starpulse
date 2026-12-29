//! What an API edit that keeps its task's lane asks to be checked over the task as it stands, so its caller reads
//! nothing of the task first. A refusal is `{refused, ...}`, in the fields the caller's error takes.

use std::fmt::Write as _;

use rusqlite::{Connection, OptionalExtension};
use serde::Deserialize;
use serde_json::{Map, Value, json};
use sha2::{Digest, Sha256};
use starpulse_contracts::task_values::{criteria_kind, proof_kind};

use crate::edit::{OPERATOR, asks};
use crate::guard::{TASK_ACTOR, freeze_refusal, session_of, unfreeze_refusal};

/// The editable columns, criteria and dependencies of the task keyed `?1` as one JSON array, which the `etag` hashes;
/// the read model's `EDITABLE_OF_KEY`.
const EDITABLE: &str = r#"SELECT json_array("tasks"."title", "tasks"."type", "tasks"."priority", "tasks"."impact", "tasks"."urgency", "tasks"."tier", "tasks"."kind", "tasks"."size", "tasks"."model", "tasks"."effort", "tasks"."milestone_id", "tasks"."source", "tasks"."follows", "tasks"."caused_by", json("tasks"."risks"), json("tasks"."lens_notes"), "tasks"."adr_needed", "tasks"."duplicate_search", "tasks"."duplicate_resolution", json(CASE WHEN NOT EXISTS (SELECT 1 FROM "task_waits" AS w WHERE w."task_id" = "tasks"."id" AND w."depends_on_task_id" IS NULL) THEN "tasks"."start_criteria" ELSE (SELECT json_group_array(json(entry) ORDER BY slot, kept, n) FROM (SELECT w."entry" AS entry, w."n" - row_number() OVER (ORDER BY w."n") + 1 AS slot, 0 AS kept, w."n" AS n FROM "task_waits" AS w WHERE w."task_id" = "tasks"."id" AND w."depends_on_task_id" IS NULL UNION ALL SELECT value, row_number() OVER (ORDER BY key) - 1, 1, key FROM json_each("tasks"."start_criteria"))) END), json("tasks"."ask"), json("tasks"."stuck"), "tasks"."description", "tasks"."plan", "tasks"."notes", "tasks"."final_summary", json("tasks"."labels"), json("tasks"."references"), json("tasks"."documentation"), json("tasks"."modified_files"), (SELECT json_group_array(json_array("kind", "n", "text", "checked", "evidence", "proof", "machine", "event")) || '' FROM (SELECT "kind", "n", "text", "checked", "evidence", "proof", "machine", "event" FROM "task_criteria" WHERE "task_id" = "tasks"."id" ORDER BY "kind", "n")), (SELECT json_group_array(json_array("depends_on_task_id")) || '' FROM (SELECT "depends_on_task_id" FROM "task_waits" WHERE "task_id" = "tasks"."id" AND "depends_on_task_id" IS NOT NULL ORDER BY "depends_on_task_id")), ((SELECT json_group_array(target."key" || '#' || c."n" ORDER BY d."n", c."n") FROM "task_waits" AS d JOIN "tasks" AS target ON target."id" = d."depends_on_task_id" JOIN "task_wait_criteria" AS w ON w."task_wait_id" = d."id" JOIN "task_criteria" AS c ON c."id" = w."task_criterion_id" WHERE d."task_id" = "tasks"."id") || '')) FROM "tasks" WHERE "tasks"."key" = ?1"#;

/// The etag of the task keyed `key`, none for a task no row holds. It hashes the values written compactly, as the read
/// model's `etag_of` does.
pub(crate) fn etag(db: &Connection, key: &str) -> rusqlite::Result<Option<String>> {
    let editable: Option<String> = db
        .prepare_cached(EDITABLE)?
        .query_row([key], |row| row.get(0))
        .optional()?;
    Ok(editable.map(|editable| {
        let values: Value = serde_json::from_str(&editable).unwrap_or_default();
        let digest = Sha256::digest(values.to_string().as_bytes());
        digest.iter().take(8).fold(String::new(), |mut hex, byte| {
            let _ = write!(hex, "{byte:02x}");
            hex
        })
    }))
}

#[derive(Clone, Default, Deserialize)]
#[serde(default, deny_unknown_fields)]
pub struct Request {
    /// The etag the request was read at, none for an edit that compares none.
    pub(crate) etag: Option<String>,
    /// The session of an agent's write that carries no comment, and the note it leaves on a task another holds.
    session: String,
    note: String,
    /// The key of the working lane, none on a board that names none.
    pub(crate) working: Option<String>,
    /// The stored ask the answer in hand names.
    ask: Value,
    /// The sign-off criterion the edit approves, `{n, text}`, and the words it was approved in.
    approve: Option<Value>,
    /// Whether the edit itself approves, which is the operator's alone, not an answer's words.
    own_approval: bool,
    said: Map<String, Value>,
    /// The acceptance criteria as the request sends them.
    criteria: Option<Vec<Value>>,
    /// The `[machine, event]` of each event proof sent that no machine accepts.
    unaccepted: Vec<(String, String)>,
    /// The stop criteria a description the edit sends states.
    pub(crate) stops: Option<Vec<Value>>,
    /// Whether the phases of each kind or type, and `default`, hold no delivery phase.
    no_pr: Map<String, Value>,
    /// Whether the Start Criteria the edit writes are the caller's own list, so a wait it leaves out is dropped.
    pub(crate) lists_waits: bool,
    /// When the write was asked for, which stamps what it meets.
    at: String,
    /// Who asks to freeze the task, none for any other edit.
    freezer: Option<String>,
    /// Who asks to lift the task's freeze, none for any other edit.
    lift: Option<Lift>,
}

/// What a request to lift a freeze is judged by beyond the task.
#[derive(Clone, Deserialize)]
#[serde(deny_unknown_fields)]
struct Lift {
    by: String,
    /// Whether the task was ever dispatched.
    started: bool,
    /// Every name a running session goes by, none where no harness says what runs.
    running: Option<Vec<String>>,
}

impl Lift {
    /// Why the freeze of `held` is not `by`'s to lift, none for a task that holds none: the task actor answers that.
    fn refused(&self, held: &Standing) -> Option<Value> {
        let frozen_by = held.record.get("frozen")?["by"].as_str()?;
        // the freezing session, as `<harness>:<session>` names it; a claude.ai URL ends in the session's bridge id
        let session = session_of(frozen_by);
        let last = session.trim_end_matches('/').rsplit('/').next();
        let gone = self.running.as_ref().is_some_and(|running| {
            !running
                .iter()
                .any(|name| name == session || Some(name.as_str()) == last)
        });
        let reason = unfreeze_refusal(held.task, frozen_by, &self.by, self.started, gone)?;
        Some(json!({ "refused": "unfreeze_refused", "task": held.task, "reason": reason }))
    }
}

/// The task as the store holds it, and as the checks read it.
pub(crate) struct Standing<'a> {
    pub(crate) task: &'a str,
    pub(crate) actor: &'a str,
    pub(crate) state: &'a str,
    pub(crate) holder: &'a str,
    pub(crate) record: &'a Map<String, Value>,
    /// The criteria rows of both checklists.
    pub(crate) criteria: &'a [Value],
}

/// What the checks leave the edit to add.
#[derive(Default)]
pub(crate) struct Allowed {
    pub(crate) note: Option<String>,
    /// What met or struck each Acceptance Criterion it numbers.
    pub(crate) met: Map<String, Value>,
    /// The kinds of wait the task holds that the list of Start Criteria sent leaves out.
    pub(crate) drop_waits: Vec<String>,
}

impl Request {
    /// Leave no note of a session that does not hold the task: the write carries its own comment.
    pub(crate) fn unnoted(&mut self) {
        self.session.clear();
    }

    /// The note a session that does not hold the working task leaves on it.
    fn noted(&self, held: &Standing) -> Option<String> {
        let other = !held.holder.is_empty() && held.holder != self.session;
        let working = self.working.as_deref() == Some(held.state);
        (!self.session.is_empty() && other && working).then(|| self.note.clone())
    }

    /// What the edit of `held` may add, or why it is refused: the answer, then the proofs, the final summary and the
    /// approval. `answer` is the operator's answer the edit records and `approves` whether the edit itself approves.
    pub(crate) fn checked(&self, held: &Standing, answered: bool) -> Result<Allowed, Value> {
        if let Some(read) = &self.approve
            && self.own_approval
            && held.actor != OPERATOR
        {
            return Err(
                json!({ "refused": "proof", "task": held.task, "deed": "approval", "number": read["n"], "proof": proof_kind::SIGN_OFF }),
            );
        }
        if let Some(reason) = self
            .freezer
            .as_ref()
            .and_then(|who| freeze_refusal(held.task, held.holder, who))
        {
            return Err(
                json!({ "refused": "freeze_refused", "task": held.task, "reason": reason }),
            );
        }
        if let Some(refusal) = self.lift.as_ref().and_then(|lift| lift.refused(held)) {
            return Err(refusal);
        }
        if answered && !self.ask.is_null() {
            let stored = stored_asks(held.record);
            if !stored.contains(&&self.ask) {
                return Err(json!({ "refused": "stale_ask", "ask": stored }));
            }
        }
        let old: Vec<Value> = held
            .criteria
            .iter()
            .filter(|each| each["kind"] == "ac")
            .cloned()
            .collect();
        let mut met = Map::new();
        if let Some(sent) = &self.criteria {
            let new = proven(&old, sent);
            self.proofs(held, &old, sent, &new)?;
            Self::places(held, sent)?;
            self.summary(held, &old, &new)?;
            met = self.words_and_strikes(held, &old, sent, &new);
        }
        self.approval(held, &old, &mut met)?;
        Ok(Allowed {
            note: self.noted(held),
            met,
            drop_waits: Vec::new(),
        })
    }

    fn proofs(
        &self,
        held: &Standing,
        old: &[Value],
        sent: &[Value],
        new: &[Value],
    ) -> Result<(), Value> {
        for item in sent {
            let proof = proof_of(item);
            if proof.0 != proof_kind::EVENT
                || old.iter().any(|was| proof_of(was) == proof)
                || !self
                    .unaccepted
                    .iter()
                    .any(|(machine, event)| *machine == proof.1 && *event == proof.2)
            {
                continue;
            }
            return Err(
                json!({ "refused": "proof_unaccepted", "machine": proof.1, "event": proof.2 }),
            );
        }
        if held.actor == TASK_ACTOR || unchanged(old, new) {
            return Ok(());
        }
        match unmet_by(old, new, held.actor == OPERATOR) {
            Some((deed, number, proof)) => Err(
                json!({ "refused": "proof", "task": held.task, "deed": deed, "number": number, "proof": proof }),
            ),
            None => Ok(()),
        }
    }

    fn summary(&self, held: &Standing, old: &[Value], new: &[Value]) -> Result<(), Value> {
        let field = |name: &str| {
            held.record
                .get(name)
                .and_then(Value::as_str)
                .unwrap_or_default()
        };
        let no_pr = [field("kind"), &field("type").to_lowercase(), "default"]
            .iter()
            .find_map(|name| self.no_pr.get(*name))
            == Some(&Value::Bool(true));
        if no_pr
            && field("finalSummary").trim().is_empty()
            && new.iter().all(resolved)
            && !old.iter().all(resolved)
        {
            return Err(json!({ "refused": "final_summary", "task": held.task }));
        }
        Ok(())
    }

    /// What met each word criterion the edit checks with words, and what struck each one it strikes.
    fn words_and_strikes(
        &self,
        held: &Standing,
        old: &[Value],
        sent: &[Value],
        new: &[Value],
    ) -> Map<String, Value> {
        let was = |item: &Value| old.iter().find(|was| was["n"] == item["n"]);
        let writer = json!({ "by": held.actor, "at": self.at });
        let mut met = Map::new();
        for item in new {
            let Some(old) = was(item).filter(|_| struck(item)) else {
                continue;
            };
            let before = evidence(old);
            // what checked a criterion says nothing of its strike
            let kept = if struck(old) { &before } else { &Value::Null };
            let mut stamped = writer.clone();
            let mut told = false;
            for key in ["to", "citation", "words"] {
                let sent = match key {
                    "to" => &place(held.task, &item["evidence"]["to"]),
                    _ => &item["evidence"][key],
                };
                let new = !sent.is_null() && *sent != before[key];
                told |= new;
                let said = if new { sent } else { &kept[key] };
                if !said.is_null() {
                    stamped[key] = said.clone();
                }
            }
            if told || item["text"] != old["text"] {
                met.insert(item["n"].to_string(), stamped);
            }
        }
        for item in sent {
            let words = item["evidence"]["words"].as_str().unwrap_or_default();
            if let Some(old) = was(item)
                && item["checked"] == true
                && !struck(item)
                && proof_of(old).0.is_empty()
                && proof_of(item).0.is_empty()
                && !words.is_empty()
                && !(old["checked"] == true && evidence(old)["words"] == words)
            {
                let mut stamped = writer.clone();
                stamped["words"] = json!(words);
                met.insert(item["n"].to_string(), stamped);
            }
        }
        met
    }

    /// Refuse a strike that went to no other criterion of its own task. The caller has read those of another task, whose
    /// numbers stay once given.
    fn places(held: &Standing, sent: &[Value]) -> Result<(), Value> {
        let numbers = numbered(sent);
        for (own, item) in numbers.iter().zip(sent).filter(|(_, item)| struck(item)) {
            let to = place(held.task, &item["evidence"]["to"]);
            let Some(number) = to["n"].as_i64().filter(|_| to["task"].is_null()) else {
                continue;
            };
            let others: Vec<i64> = numbers.iter().copied().filter(|n| n != own).collect();
            if !others.contains(&number) {
                return Err(
                    json!({ "refused": "strike_lost", "task": held.task, "number": number, "numbers": others }),
                );
            }
        }
        Ok(())
    }

    fn approval(
        &self,
        held: &Standing,
        old: &[Value],
        met: &mut Map<String, Value>,
    ) -> Result<(), Value> {
        let Some(read) = &self.approve else {
            return Ok(());
        };
        let found = old.iter().find(|item| {
            item["n"] == read["n"]
                && item["text"] == read["text"]
                && proof_of(item).0 == proof_kind::SIGN_OFF
        });
        let Some(item) = found else {
            return Err(json!({
                "refused": "stale_approval",
                "acceptanceCriteria": held.record.get("acceptanceCriteria"),
            }));
        };
        if !resolved(item) {
            let mut stamped = json!({ "by": OPERATOR, "at": self.at });
            for (key, value) in &self.said {
                stamped[key] = value.clone();
            }
            met.insert(item["n"].to_string(), stamped);
        }
        Ok(())
    }
}

/// The kinds of wait `record` holds that the Start Criteria `sent` leave out. A list of pushbacks only declares them,
/// so it removes nothing.
pub(crate) fn omitted_waits(record: &Map<String, Value>, sent: &Value) -> Vec<String> {
    let sent = sent.as_array().map_or(&[][..], Vec::as_slice);
    if !sent.is_empty()
        && sent
            .iter()
            .all(|each| each["kind"] == criteria_kind::PUSHBACK)
    {
        return Vec::new();
    }
    let held = record.get("startCriteria").and_then(Value::as_array);
    let mut omitted: Vec<String> = held
        .into_iter()
        .flatten()
        .filter_map(|each| each["kind"].as_str())
        .filter(|kind| {
            [criteria_kind::EVENT, criteria_kind::MILESTONE].contains(kind)
                && !sent.iter().any(|each| each["kind"] == *kind)
        })
        .map(str::to_owned)
        .collect();
    omitted.sort();
    omitted.dedup();
    omitted
}

/// The asks the task stores, answered or not.
fn stored_asks(record: &Map<String, Value>) -> Vec<&Value> {
    let entries = record.get("startCriteria").and_then(Value::as_array);
    let mut stored: Vec<&Value> = asks(entries.map_or(&[], Vec::as_slice)).collect();
    stored.extend(record.get("ask").filter(|ask| !ask.is_null()));
    stored
}

/// What proves `item`: the proof, machine and event, all empty for a word criterion.
fn proof_of(item: &Value) -> (&str, &str, &str) {
    let text = |key: &str| item[key].as_str().unwrap_or_default();
    match text("proof") {
        "" | proof_kind::WORD => ("", "", ""),
        proof_kind::EVENT => (proof_kind::EVENT, text("machine"), text("event")),
        proof => (proof, "", ""),
    }
}

/// What met or struck the stored `item`, which holds it as JSON text.
fn evidence(item: &Value) -> Value {
    serde_json::from_str(item["evidence"].as_str().unwrap_or_default()).unwrap_or_default()
}

/// Where a strike on the task keyed `key` went, naming no task for one of its own.
fn place(key: &str, to: &Value) -> Value {
    let mut place = to.clone();
    if let Some(named) = place.as_object_mut() {
        named.retain(|_, held| {
            !held.is_null()
                && held
                    .as_str()
                    .is_none_or(|task| !task.eq_ignore_ascii_case(key))
        });
    }
    place
}

/// The struck span `item`'s text opens with and the note after it, none for a text that opens with none.
fn strike(item: &Value) -> Option<(&str, &str)> {
    let text = item["text"].as_str().unwrap_or_default().trim();
    let (head, note) = text.strip_prefix("~~")?.split_once("~~")?;
    (!head.trim().is_empty() && !note.contains("~~")).then(|| (head.trim(), note.trim()))
}

fn strike_note(item: &Value) -> Option<&str> {
    strike(item).map(|(_, note)| note)
}

/// Whether `now` words the open criterion `was` as it is, struck through or not.
fn worded_as(was: &Value, now: &Value) -> bool {
    let held = was["text"].as_str().unwrap_or_default();
    // a strike marks no second span, so one of a text that holds marks leaves them out
    was["text"] == now["text"]
        || strike(now).is_some_and(|(span, _)| span == held.replace("~~", "").trim())
}

/// The number each of the `sent` items of a checklist holds once stored: its own, else the next after the highest sent.
pub(crate) fn numbered(sent: &[Value]) -> Vec<i64> {
    let number = |item: &Value| item["n"].as_i64();
    let mut following = sent.iter().filter_map(number).max().unwrap_or(0);
    sent.iter()
        .map(|item| {
            number(item).unwrap_or_else(|| {
                following += 1;
                following
            })
        })
        .collect()
}

pub(crate) fn struck(item: &Value) -> bool {
    strike_note(item).is_some()
}

/// Whether `item` is the task's merge criterion: one a merged pull request meets, not struck.
pub(crate) fn counts_merge(item: &Value) -> bool {
    item["machine"] == "pull-request" && item["event"] == "PR_MERGED" && !struck(item)
}

fn resolved(item: &Value) -> bool {
    item["checked"] == true || struck(item)
}

/// The `sent` criteria, each holding the proof it names, else that of the `old` one of its number.
fn proven(old: &[Value], sent: &[Value]) -> Vec<Value> {
    sent.iter()
        .map(|item| {
            let mut item = item.clone();
            if item["proof"].as_str().unwrap_or_default().is_empty()
                && let Some(was) = old.iter().find(|was| was["n"] == item["n"])
            {
                for key in ["proof", "machine", "event"] {
                    item[key] = was[key].clone();
                }
            }
            item
        })
        .collect()
}

/// Whether `new` lists the `old` criteria as they are.
pub(crate) fn unchanged(old: &[Value], new: &[Value]) -> bool {
    old.len() == new.len()
        && old.iter().zip(new).all(|(was, now)| {
            was["n"] == now["n"]
                && was["text"] == now["text"]
                && was["checked"] == now["checked"]
                && proof_of(was) == proof_of(now)
        })
}

/// Why the writer of the `new` criteria over the `old` ones meets one it may not, as the deed, number and proof. Only
/// the operator checks a criterion the agent's word does not prove, or strikes or removes a sign-off; no one strikes
/// with no reason, removes any other criterion or rewords an open one.
fn unmet_by(old: &[Value], new: &[Value], operator: bool) -> Option<(&'static str, Value, String)> {
    if !operator {
        for was in old
            .iter()
            .filter(|was| proof_of(was).0 == proof_kind::SIGN_OFF)
        {
            let removed = ("removal", was["n"].clone(), proof_kind::SIGN_OFF.to_owned());
            let Some(now) = new.iter().find(|now| now["n"] == was["n"]) else {
                return Some(removed);
            };
            if proof_of(now) != proof_of(was) {
                return Some(removed);
            }
            if struck(now) && !struck(was) {
                return Some(("strike", was["n"].clone(), proof_kind::SIGN_OFF.to_owned()));
            }
        }
    }
    // a write that misnumbers a criterion is told so, not that it removes the one it means
    let misnumbered = new
        .iter()
        .any(|item| !item["n"].is_null() && !old.iter().any(|was| was["n"] == item["n"]));
    for was in old.iter().filter(|was| proof_of(was).0 != "sign-off") {
        let deed = match new.iter().find(|now| now["n"] == was["n"]) {
            None if misnumbered => continue,
            None => "removal",
            Some(now) if !resolved(was) && !worded_as(was, now) => "rewording",
            Some(_) => continue,
        };
        let proof = Some(proof_of(was).0).filter(|proof| !proof.is_empty());
        return Some((deed, was["n"].clone(), proof.unwrap_or("word").to_owned()));
    }
    for item in new {
        let was = old.iter().find(|was| was["n"] == item["n"]);
        // the held proof first: a write that turns a criterion into a word one does not check it
        let proof = [
            was.map_or("", |was| proof_of(was).0),
            proof_of(item).0,
            proof_kind::WORD,
        ]
        .into_iter()
        .find(|proof| !proof.is_empty())
        .unwrap_or(proof_kind::WORD);
        let kept = was.is_some_and(|was| {
            let same =
                proof_of(was) == proof_of(item) && (was["text"] == item["text"] || struck(item));
            was["checked"] == true && (proof_of(item).0.is_empty() || same)
        });
        if !operator && proof != proof_kind::WORD && item["checked"] == true && !kept {
            return Some(("check", item["n"].clone(), proof.to_owned()));
        }
        if strike_note(item) == Some("") && was.is_none_or(|was| was["text"] != item["text"]) {
            return Some(("no_reason", item["n"].clone(), proof.to_owned()));
        }
    }
    None
}
