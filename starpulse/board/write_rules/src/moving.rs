//! A lane move, or a move asked of the task actor, judged and planned over the task as it stands, so its caller reads
//! none of it first. The caller sends what the board declares and who is running; what turns on the task is decided
//! here. A refusal is `{refused, ...}`, in the fields the caller's error takes.

use std::collections::BTreeMap;

use serde::{Deserialize, Serialize};
use serde_json::{Map, Value, json};
use starpulse_contracts::task_values::criteria_kind;

use crate::edit::OPERATOR;
use crate::guard::TASK_ACTOR;

/// The keys of the lanes a move reads, none for a role the board draws no lane for.
#[derive(Clone, Default, Deserialize)]
#[serde(default, deny_unknown_fields)]
struct Lanes {
    ready: Option<String>,
    waiting: Option<String>,
    attention: Option<String>,
    working: Option<String>,
    resting: Option<String>,
}

#[derive(Clone, Deserialize)]
#[serde(deny_unknown_fields)]
#[expect(
    clippy::struct_excessive_bools,
    reason = "each flag is one fact the caller sends of the writer"
)]
pub struct Moving {
    /// The lane the edit's status names, and the lane it asks the task actor for.
    to: Option<String>,
    request_to: Option<String>,
    /// By source lane, the lanes it offers and the writers each takes, none for any writer.
    moves: BTreeMap<String, BTreeMap<String, Vec<String>>>,
    /// The source lanes a session may ask `request_to` from, and those from which it asks for `to` and never edits.
    askable: Vec<String>,
    not_edits: Vec<String>,
    /// The lanes the attention lane bars this writer from while the parked question is unanswered.
    barred: Vec<String>,
    /// The roles that close a task with a reason.
    close_roles: Vec<String>,
    lanes: Lanes,
    /// Whether the writer is an agent, and whether it is a session, named or not.
    agent: bool,
    asks: bool,
    session: String,
    by: String,
    /// A close's reason, the comment that records it and the one that records its request.
    reason: Option<String>,
    closing: String,
    close_requested: String,
    /// Whether the task was ever dispatched, and whether the writer is a Remote Control session.
    started: bool,
    remote: bool,
    /// Whether the edit's ask is one drawn for the status, which a move only asked for leaves out.
    drop_ask: bool,
    /// The ask a move into the attention lane drafts from free text, its `happened` left for that text.
    unasked: Map<String, Value>,
}

/// What a move makes of the edit.
#[derive(Default, Serialize)]
pub struct Planned {
    pub changes: Map<String, Value>,
    pub comments: Vec<String>,
    /// The request of the task actor the edit records.
    pub requested: Option<Value>,
    /// The writes the board's rules judge before the edit is made, the task actor making that move later.
    pub trials: Vec<Trial>,
    /// Whether the task is, or was, in the working lane.
    pub phase: bool,
    /// Whether the edit carries a close's comment, so a note of a session that does not hold the task is not added.
    pub closing: bool,
}

/// One write the rules judge and nothing makes: the edit's, as `actor` with `changes`.
#[derive(Serialize)]
pub struct Trial {
    pub actor: String,
    pub changes: Map<String, Value>,
    /// The comments it carries, none for the edit's own.
    pub comments: Option<Vec<String>>,
    /// Whether its warnings are the writer's to hear, its refusal stopping nothing.
    pub warns: bool,
}

/// The task a move is planned over.
pub(crate) struct Moved<'a> {
    pub(crate) task: &'a str,
    pub(crate) actor: &'a str,
    pub(crate) state: &'a str,
    pub(crate) holder: &'a str,
    pub(crate) record: &'a Map<String, Value>,
    /// The status each lane key is spelled as.
    pub(crate) statuses: &'a dyn Fn(&str) -> String,
}

impl Moving {
    /// What the move of `held` makes of the edit's `changes` and `comments`.
    ///
    /// # Errors
    ///
    /// The refusal of a move the task does not take.
    pub(crate) fn planned(
        &self,
        held: &Moved,
        changes: &Map<String, Value>,
        comments: &[String],
    ) -> Result<Planned, Value> {
        let source = held.state;
        let lane = self.to.as_deref().unwrap_or(source);
        let at = |role: &Option<String>, key: &str| role.as_deref() == Some(key);
        let resume = at(&self.lanes.working, lane)
            && at(&self.lanes.waiting, source)
            && self.remote
            && self.started;
        let relayed = at(&self.lanes.waiting, source)
            && self
                .request_to
                .as_deref()
                .is_some_and(|to| at(&self.lanes.ready, to));
        let session_asks = self
            .request_to
            .as_deref()
            .filter(|_| held.actor != OPERATOR && !relayed);
        let mut comment = comments.first().cloned().unwrap_or_default();
        if let Some(target) = session_asks {
            if !self.askable.iter().any(|lane| lane == source) {
                return Err(json!({ "refused": "move_request_refused" }));
            }
            self.started_in_ready(held, target)?;
            self.unanswered(held, target)?;
            if at(&self.lanes.resting, source) && !comment.contains("Reopened from Done: ") {
                comment = format!("Reopened from Done: {}", comment.trim());
            }
        }
        self.refused(held, lane, resume)?;
        let moves = lane != source;
        let closing = self.reason.is_some() && moves;
        if closing {
            comment = joined(&self.closing, &comment);
        }
        let mut planned = Planned {
            changes: changes.clone(),
            phase: at(&self.lanes.working, source) || at(&self.lanes.working, lane),
            closing,
            ..Planned::default()
        };
        if closing && self.asks {
            // judged as its writer's: the task actor, who makes the close, meets no rule
            planned.trials.push(Trial {
                actor: held.actor.to_owned(),
                changes: changes.clone(),
                comments: Some(vec![comment.clone()]),
                warns: false,
            });
            if planned.changes.remove("status").is_some() {
                comment = comment.replacen(&self.closing, &self.close_requested, 1);
                let reason = self.reason.as_deref().unwrap_or_default();
                planned.request("close", &self.by, reason, None);
            }
        } else if moves && (held.actor == OPERATOR || resume) {
            planned.changes.remove("status");
            if self.drop_ask {
                planned.changes.remove("ask");
            }
            let by = if held.actor == OPERATOR {
                OPERATOR
            } else {
                &self.by
            };
            planned.request("move", by, comment.trim(), Some(lane));
            comment = format!("Asked to move to {lane}.");
        }
        if planned.requested.is_none()
            && let Some(target) = self.request_to.as_deref()
        {
            planned.request("move", &self.by, comment.trim(), Some(target));
            // the task actor writes the move, so a session hears now what the board's rules say of it
            if session_asks.is_some() {
                let trial = self.trial(&planned, held, TASK_ACTOR, target, &comment);
                planned.trials.push(trial);
            }
        }
        let asked = planned.requested.as_ref();
        if held.actor == OPERATOR
            && let Some(target) = asked
                .filter(|request| request["kind"] == "move")
                .and_then(|request| request["lane"].as_str())
                .map(str::to_owned)
        {
            // the task actor writes the move, so the operator hears now which lane rules it breaks
            let mut trial = self.trial(&planned, held, OPERATOR, &target, &comment);
            trial.warns = true;
            planned.trials.push(trial);
        }
        planned.comments = comments.to_vec();
        if planned.comments.is_empty() {
            planned.comments.push(comment);
        } else {
            planned.comments[0] = comment;
        }
        Ok(planned)
    }

    /// The edit judged as `actor` making the move to `lane` itself. A move into the attention lane with a `comment` and
    /// no ask of its own is judged with the one that text drafts.
    fn trial(
        &self,
        planned: &Planned,
        held: &Moved,
        actor: &str,
        lane: &str,
        comment: &str,
    ) -> Trial {
        let mut changes = planned.changes.clone();
        if self.drop_ask {
            changes.remove("ask");
        }
        let happened = comment.split_whitespace().collect::<Vec<_>>().join(" ");
        let asks = changes.contains_key("ask") || changes.contains_key("stuck");
        if self.lanes.attention.as_deref() == Some(lane) && !happened.is_empty() && !asks {
            let mut ask = self.unasked.clone();
            ask.insert("happened".to_owned(), Value::String(happened));
            changes.insert("ask".to_owned(), Value::Object(ask));
        }
        changes.insert("status".to_owned(), json!((held.statuses)(lane)));
        Trial {
            actor: actor.to_owned(),
            changes,
            comments: None,
            warns: false,
        }
    }

    /// Why the edit may not move `held` to `lane`.
    fn refused(&self, held: &Moved, lane: &str, resume: bool) -> Result<(), Value> {
        let resting = self.lanes.resting.as_deref();
        if self.reason.is_some() {
            if Some(lane) != resting {
                return Err(json!({ "refused": "reason_without_done" }));
            }
            // a close sent again to a task already Done holds, like any move to its own lane
            return if held.state == lane {
                Ok(())
            } else {
                self.close(held)
            };
        }
        if lane == held.state || resume {
            return Ok(());
        }
        let refused = self
            .started_in_ready(held, lane)
            .and_then(|()| self.unanswered(held, lane))
            .and_then(|()| {
                if self.asks && self.not_edits.iter().any(|source| source == held.state) {
                    return Err(
                        json!({ "refused": "not_an_edit", "task": held.task, "state": held.state, "column": lane }),
                    );
                }
                self.offered(held, lane)?;
                self.holder(held)
            });
        refused.map_err(|mut refusal| {
            if Some(lane) == resting && self.close(held).is_ok() {
                refusal["done_hint"] = json!(true);
            }
            refusal
        })
    }

    fn started_in_ready(&self, held: &Moved, lane: &str) -> Result<(), Value> {
        if self.started && self.lanes.ready.as_deref() == Some(lane) {
            return Err(json!({ "refused": "started_not_ready", "task": held.task }));
        }
        Ok(())
    }

    /// The bar on leaving the attention lane while the parked question's `operator_answer` criterion is unmet.
    fn unanswered(&self, held: &Moved, lane: &str) -> Result<(), Value> {
        let entries = held.record.get("startCriteria").and_then(Value::as_array);
        let open = entries.into_iter().flatten().any(|entry| {
            entry["kind"] == criteria_kind::OPERATOR_ANSWER
                && !crate::refusal::truthy(&entry["met"])
        });
        if open
            && self.lanes.attention.as_deref() == Some(held.state)
            && self.barred.iter().any(|barred| barred == lane)
        {
            return Err(json!({ "refused": "ask_unanswered", "task": held.task }));
        }
        Ok(())
    }

    /// Whether the machine offers the writer the move to `lane`.
    fn offered(&self, held: &Moved, lane: &str) -> Result<(), Value> {
        let offered = self.moves.get(held.state);
        match offered.and_then(|offered| offered.get(lane)) {
            None => {
                let moves: Vec<&String> = offered.into_iter().flat_map(BTreeMap::keys).collect();
                Err(
                    json!({ "refused": "no_such_move", "task": held.task, "state": held.state, "column": lane, "moves": moves }),
                )
            }
            Some(writers) if !writers.is_empty() && !writers.iter().any(|w| w == held.actor) => {
                Err(
                    json!({ "refused": "not_permitted", "task": held.task, "column": lane, "actor": held.actor }),
                )
            }
            Some(_) => Ok(()),
        }
    }

    /// The bar on an agent session writing a task another session holds in the working lane.
    fn holder(&self, held: &Moved) -> Result<(), Value> {
        let other = !held.holder.is_empty() && held.holder != self.session;
        if self.agent
            && !self.session.is_empty()
            && other
            && self.lanes.working.as_deref() == Some(held.state)
        {
            return Err(
                json!({ "refused": "held_by_another", "task": held.task, "holder": held.holder, "session": self.session }),
            );
        }
        Ok(())
    }

    /// Why the writer may not close `held` to Done with a reason, which skips the machine's writers.
    fn close(&self, held: &Moved) -> Result<(), Value> {
        let resting = self.lanes.resting.as_deref().unwrap_or_default();
        let offered = self.moves.get(held.state);
        if !offered.is_some_and(|offered| offered.contains_key(resting)) {
            return self.offered(held, resting);
        }
        let role = match held.actor {
            OPERATOR => "operator",
            actor if actor.contains('/') => "actor",
            _ if !self.agent || self.session.is_empty() => "",
            _ if held.holder == self.session => "holder",
            _ => "non_holder",
        };
        if self
            .close_roles
            .iter()
            .any(|allowed| allowed == "anyone" || allowed == role)
        {
            return Ok(());
        }
        let mut allowed = self.close_roles.clone();
        allowed.sort();
        allowed.dedup();
        Err(
            json!({ "refused": "close_not_allowed", "task": held.task, "allowed": allowed, "role": role }),
        )
    }
}

impl Planned {
    fn request(&mut self, kind: &str, by: &str, reason: &str, lane: Option<&str>) {
        let mut payload = json!({ "kind": kind, "by": by, "reason": reason });
        if let Some(lane) = lane {
            payload["lane"] = json!(lane);
        }
        self.requested = Some(payload);
    }
}

/// `first` and the text of `second`, one to a line, each only where it holds any.
fn joined(first: &str, second: &str) -> String {
    [first, second.trim()]
        .into_iter()
        .filter(|part| !part.is_empty())
        .collect::<Vec<_>>()
        .join("\n")
}
