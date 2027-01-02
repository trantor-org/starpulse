//! A park judged and planned over the task as it stands, so its caller reads none of it first: what refuses a wait or
//! an ask of the operator, and the fields, comment and request of the task actor the park writes. The writer plans it in
//! the write's own transaction; a process no writer serves plans it over the store the same way. A refusal is
//! `{refused, ...}`, in the fields the caller's error takes.

use serde::{Deserialize, Serialize};
use serde_json::{Map, Value, json};
use starpulse_contracts::task_values::{criteria_kind, lift_name, proof_kind};
use starpulse_engine::pull_values::link_role;
use starpulse_engine::{Stop, Store, bound};

use crate::ask_rules;
use crate::board;
use crate::request::struck;
use crate::waits::{self, Waits};

#[derive(Clone, Copy, Deserialize)]
#[serde(rename_all = "camelCase")]
enum Reason {
    UntilTask,
    Until,
    Operator,
}

impl Reason {
    fn name(self) -> &'static str {
        match self {
            Self::UntilTask => "untilTask",
            Self::Until => "until",
            Self::Operator => "operator",
        }
    }
}

/// The keys of the lanes a park reads, none for a role the board draws no lane for.
#[derive(Clone, Default, Deserialize)]
#[serde(default, deny_unknown_fields)]
struct Lanes {
    ready: Option<String>,
    review: Option<String>,
    waiting: Option<String>,
    attention: Option<String>,
    working: Option<String>,
    resting: Option<String>,
}

#[derive(Clone, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Park {
    reason: Reason,
    /// The tasks, event criteria or ask the park waits on; null for an `operator` park that names none.
    value: Value,
    comment: String,
    /// An `operator` park's ask as the one paragraph that displays it.
    #[serde(default)]
    rendered: String,
    /// Whether an agent session asks, and which; `by` names who the request is made for.
    agent: bool,
    session: String,
    by: String,
    lanes: Lanes,
    /// The names the alert rules publish, none for a board that names no alert rules.
    #[serde(default)]
    alerts: Option<Vec<String>>,
    /// The board name the bridge publishes under, none where any is taken.
    #[serde(default)]
    board_name: Option<String>,
}

/// What a park writes, and what the task was before it.
#[derive(Default, Serialize)]
pub struct Planned {
    pub changes: Map<String, Value>,
    pub comment: String,
    pub events: Vec<(String, Value)>,
    pub drop_waits: Vec<String>,
    pub withdraw_ask: bool,
    /// `{state, assignee, dependencies}` of the task as it stood, and the `requested` request the park makes.
    pub before: Value,
}

/// Why a park stops: a refusal the caller names, or a store that failed.
pub enum Halt {
    Refused(Value),
    Failed(Stop),
}

impl From<rusqlite::Error> for Halt {
    fn from(error: rusqlite::Error) -> Self {
        Self::Failed(error.into())
    }
}

fn refused(refusal: Value) -> Halt {
    Halt::Refused(refusal)
}

/// Refuse the event criteria `found` the task `key` may not wait on, `alerts` the names the alert rules publish.
pub(crate) fn event_waits(
    db: &dyn Store,
    id: &str,
    key: &str,
    awaits_merge: bool,
    found: &[Value],
    alerts: Option<&[String]>,
    board_name: Option<&str>,
) -> Result<(), Halt> {
    let readable = |each: &Value| {
        each["kind"] == criteria_kind::EVENT && waits::readable(text(each, "subject"))
    };
    if !found.iter().all(readable) {
        return Err(refused(json!({ "refused": "needs_event_subjects" })));
    }
    let subjects: Vec<String> = found
        .iter()
        .map(|each| text(each, "subject").to_owned())
        .collect();
    for subject in &subjects {
        let reason = board_name
            .and_then(|board| waits::elsewhere(board, subject))
            .or_else(|| alerts.and_then(|names| unpublished(names, subject)));
        if let Some(reason) = reason {
            return Err(refused(
                json!({ "refused": "never_fires", "reason": reason }),
            ));
        }
        // a declared rule publishes its first firing with no event before it
        if alerts.is_some() && waits::is_firing(subject) {
            continue;
        }
        let one = Waits::of_park(Vec::new(), Vec::new(), vec![subject.clone()]);
        if let Some(refusal) = one.refusal(db, key)? {
            return Err(refused(refusal));
        }
    }
    own_merge(db, id, key, awaits_merge, &subjects)
}

/// Why a wait on `subject` can never release, when it names an alert rule no alert rule publishes.
fn unpublished(names: &[String], subject: &str) -> Option<String> {
    let mut parts = subject.rsplitn(4, '.');
    let (event, rule, entity, prefix) =
        (parts.next()?, parts.next()?, parts.next()?, parts.next()?);
    if entity != "alert" || names.iter().any(|name| name == rule) {
        return None;
    }
    let refusal = format!("no alert rule publishes '{rule}'");
    let sought = waits::subject_key(subject);
    let near = names
        .iter()
        .find(|name| waits::subject_key(&format!("{prefix}.alert.{name}.{event}")) == sought);
    Some(match near {
        Some(near) => format!("{refusal}; the rule publishes {prefix}.alert.{near}.{event}"),
        None => format!("{refusal}, so {subject} never fires"),
    })
}

/// The task a park is planned over.
struct Parking<'a> {
    db: &'a dyn Store,
    id: &'a str,
    key: &'a str,
    record: &'a Map<String, Value>,
    state: &'a str,
    /// Whether a policy holds the task from done until its work merges.
    awaits_merge: bool,
}

fn text<'a>(value: &'a Value, key: &str) -> &'a str {
    value[key].as_str().unwrap_or_default()
}

fn items<'a>(record: &'a Map<String, Value>, field: &str) -> &'a [Value] {
    record
        .get(field)
        .and_then(Value::as_array)
        .map_or(&[], Vec::as_slice)
}

fn truthy_field<'a>(record: &'a Map<String, Value>, field: &str) -> Option<&'a Value> {
    record
        .get(field)
        .filter(|value| crate::refusal::truthy(value))
}

fn squash(text: &str) -> String {
    text.split_whitespace()
        .collect::<Vec<_>>()
        .join(" ")
        .to_lowercase()
}

/// What an ask asks: its blocker and options, whatever the case or spacing.
fn ask_key(ask: &Value) -> (String, Vec<String>) {
    let options = ask["options"].as_array().map_or(&[][..], Vec::as_slice);
    let options = options.iter().filter_map(Value::as_str).map(squash);
    (squash(text(ask, "blocker")), options.collect())
}

/// Whether the stuck mark is the actor's on a holder that made no progress, which puts no question to the operator.
fn no_progress(stuck: &Value) -> bool {
    let lifted = stuck["lifted_by"].as_array().into_iter().flatten();
    lifted
        .filter_map(Value::as_str)
        .any(|lift| lift == lift_name::WAIT)
}

/// The met `operator_answer` criterion that answered `ask`.
fn answer_of<'a>(record: &'a Map<String, Value>, ask: &Value) -> Option<&'a Value> {
    items(record, "startCriteria").iter().find(|entry| {
        entry["kind"] == criteria_kind::OPERATOR_ANSWER
            && entry["met"] == true
            && entry["ask"] == *ask
    })
}

/// The tasks `ids` names, and those of its ids that name one criterion (`TASK-N#K`).
fn named_waits(ids: &Value) -> Result<(Vec<String>, Vec<String>), Halt> {
    let listed = ids.as_array().filter(|ids| !ids.is_empty());
    let named: Option<Vec<&str>> = listed.and_then(|ids| {
        ids.iter()
            .map(|id| id.as_str().map(str::trim).filter(|name| !name.is_empty()))
            .collect()
    });
    let Some(named) = named else {
        return Err(refused(json!({ "refused": "needs_task_ids" })));
    };
    let (mut tasks, mut needs) = (Vec::new(), Vec::new());
    for name in named {
        let task = name
            .split_once('#')
            .map_or(name, |(task, _)| task)
            .to_owned();
        if !tasks.contains(&task) {
            tasks.push(task);
        }
        if name.contains('#') && !needs.iter().any(|need| need == name) {
            needs.push(name.to_owned());
        }
    }
    Ok((tasks, needs))
}

impl Park {
    /// What the park of the task `key` writes over `record` as it stands, held in the lane `state` by `holder`.
    ///
    /// # Errors
    ///
    /// The refusal of a park the task does not take, or a store that failed.
    pub fn planned(
        &self,
        db: &dyn Store,
        key: &str,
        record: &Map<String, Value>,
        (state, holder): (&str, &str),
        awaits_merge: bool,
    ) -> Result<Planned, Halt> {
        let id = board::found(db, key)?.ok_or_else(|| refused(json!({ "refused": "not_held" })))?;
        let parking = Parking {
            db,
            id: &id,
            key,
            record,
            state,
            awaits_merge,
        };
        let lanes = &self.lanes;
        let (working, attention) = (lanes.working.as_deref(), lanes.attention.as_deref());
        let holds = self.agent && !self.session.is_empty() && holder == self.session;
        if self.agent
            && !self.session.is_empty()
            && !holder.is_empty()
            && Some(state) == working
            && holder != self.session
        {
            return Err(refused(
                json!({ "refused": "held_by_another", "task": key, "holder": holder, "session": self.session }),
            ));
        }
        let before = json!({ "state": state, "assignee": holder, "dependencies": record.get("dependencies") });
        let mut planned = Planned {
            before,
            ..Planned::default()
        };
        if matches!(self.reason, Reason::Operator)
            && self.value.is_null()
            && Some(state) == attention
        {
            self.withdraw(&parking, holds, holder, &mut planned)?;
            return Ok(planned);
        }
        self.reaches(key, state, holds)?;
        let requested = [working, attention, lanes.review.as_deref()].contains(&Some(state));
        let parked = Some(state) == attention;
        let asked = match self.reason {
            Reason::Operator if self.value.is_null() => {
                return Err(refused(json!({ "refused": "missing_reason" })));
            }
            Reason::Operator => self.rendered.clone(),
            Reason::Until if requested && self.comment.is_empty() => {
                "its start criteria".to_owned()
            }
            Reason::UntilTask | Reason::Until => self.comment.clone(),
        };
        let (request, comment) = match self.reason {
            Reason::Operator if !parked => (
                Some("ask"),
                format!("Asked to put this in front of the operator.\n\n{asked}"),
            ),
            Reason::Until if requested => (Some("wait"), format!("Asked to wait: {asked}")),
            Reason::UntilTask if requested && Some(state) != working => {
                (Some("wait"), format!("Asked to wait: {asked}"))
            }
            // the dependency parks it, so no request moves the task; this one only keeps who asked, for the actor's end
            Reason::UntilTask if Some(state) == working => (Some("park"), asked.clone()),
            _ => (None, asked.clone()),
        };
        planned.comment = comment;
        if let Some(kind) = request {
            planned.request(kind, &self.by, &asked, None);
        }
        match self.reason {
            Reason::UntilTask => self.on_tasks(&parking, &mut planned)?,
            Reason::Until => self.on_events(&parking, &mut planned)?,
            Reason::Operator => self.on_operator(&parking, &mut planned)?,
        }
        Ok(planned)
    }

    /// Refuse a park the lane `state` does not take.
    fn reaches(&self, key: &str, state: &str, holds: bool) -> Result<(), Halt> {
        let lanes = &self.lanes;
        let settles = [&lanes.ready, &lanes.review, &lanes.waiting];
        let mut parkable: Vec<&Option<String>> = vec![&lanes.working];
        match self.reason {
            Reason::UntilTask => {
                parkable.push(&lanes.attention);
                parkable.extend(settles);
            }
            Reason::Until => {
                parkable.extend([&lanes.attention, &lanes.review, &lanes.waiting]);
            }
            Reason::Operator if holds => parkable.push(&lanes.attention),
            Reason::Operator => {}
        }
        if !parkable.iter().any(|lane| lane.as_deref() == Some(state)) {
            return Err(refused(
                json!({ "refused": "not_parkable", "task": key, "state": state }),
            ));
        }
        if matches!(self.reason, Reason::UntilTask) && lanes.working.as_deref() != Some(state) {
            let named = self.value.as_array().into_iter().flatten();
            let criterion = named.filter_map(Value::as_str).find(|id| id.contains('#'));
            if let Some(criterion) = criterion {
                return Err(refused(
                    json!({ "refused": "criterion_wait_lane", "criterion": criterion }),
                ));
            }
        }
        let column = match self.reason {
            Reason::Operator => &lanes.attention,
            Reason::UntilTask | Reason::Until => &lanes.waiting,
        };
        if column.is_none() {
            return Err(refused(
                json!({ "refused": "no_park_lane", "task": key, "reason": self.reason.name() }),
            ));
        }
        Ok(())
    }

    /// Wait on the tasks the value names, kept after the dependencies the task has.
    fn on_tasks(&self, parking: &Parking, planned: &mut Planned) -> Result<(), Halt> {
        let (tasks, needs) = named_waits(&self.value)?;
        let waits = Waits::of_park(tasks.clone(), needs.clone(), Vec::new());
        if let Some(refusal) = waits.refusal(parking.db, parking.key)? {
            return Err(refused(refusal));
        }
        self.past_milestone(parking, planned)?;
        planned.kept(parking.record, "dependencies", tasks);
        if !needs.is_empty() {
            planned.kept(parking.record, "dependencyNeeds", needs);
        }
        // a blocked task is past no event wait: they stay beside the new one
        let blocked = self.lanes.waiting.as_deref() == Some(parking.state);
        if !blocked && truthy_field(parking.record, "startCriteria").is_some() {
            planned
                .changes
                .insert("startCriteria".to_owned(), json!([]));
        }
        self.past_reason(parking, planned)
    }

    /// Wait for the first of the event criteria the value holds, which replace those the task waits on.
    fn on_events(&self, parking: &Parking, planned: &mut Planned) -> Result<(), Halt> {
        self.past_reason(parking, planned)?;
        let found = self.value.as_array().map(Vec::as_slice).unwrap_or_default();
        if found.is_empty() {
            return Err(refused(json!({ "refused": "needs_event_subjects" })));
        }
        event_waits(
            parking.db,
            parking.id,
            parking.key,
            parking.awaits_merge,
            found,
            self.alerts.as_deref(),
            self.board_name.as_deref(),
        )?;
        planned
            .changes
            .insert("startCriteria".to_owned(), self.value.clone());
        self.past_milestone(parking, planned)
    }

    /// Store the holder's own ask, unless the task may not make it or repeats one the operator answered.
    fn on_operator(&self, parking: &Parking, planned: &mut Planned) -> Result<(), Halt> {
        let ask = &self.value;
        let broken = ask_rules::refusal(ask).map_err(|why| Halt::Failed(Stop::Malformed(why)))?;
        if let Some((field, message)) = broken {
            return Err(refused(
                json!({ "refused": "invalid_ask", "field": format!("operator.{field}"), "message": message }),
            ));
        }
        if let Some(sign_off) = ask.get("signOff") {
            let criteria = items(parking.record, "acceptanceCriteria");
            let open = |item: &&Value| {
                item["proof"] == proof_kind::SIGN_OFF && item["checked"] != true && !struck(item)
            };
            if !criteria
                .iter()
                .filter(open)
                .any(|item| item["n"] == *sign_off)
            {
                let numbers: Vec<String> = criteria
                    .iter()
                    .filter(open)
                    .map(|item| item["n"].to_string())
                    .collect();
                let numbers = if numbers.is_empty() {
                    "none".to_owned()
                } else {
                    numbers.join(", ")
                };
                let message = format!(
                    "criterion {sign_off} is no open sign-off criterion of the task: its open ones are {numbers}"
                );
                return Err(refused(
                    json!({ "refused": "invalid_ask", "field": "operator.signOff", "message": message }),
                ));
            }
        }
        let stored = truthy_field(parking.record, "ask");
        if let Some(stored) = stored.filter(|stored| ask_key(stored) == ask_key(ask))
            && let Some(answered) = answer_of(parking.record, stored)
        {
            return Err(refused(
                json!({ "refused": "ask_repeated", "evidence": answered["evidence"] }),
            ));
        }
        planned.changes.insert("ask".to_owned(), ask.clone());
        Ok(())
    }

    /// Drop the open ask of a task in Needs attention, which its holder alone does, and ask the actor to move it back.
    fn withdraw(
        &self,
        parking: &Parking,
        holds: bool,
        holder: &str,
        planned: &mut Planned,
    ) -> Result<(), Halt> {
        let key = parking.key;
        let not_withdrawn = |why: String| {
            refused(json!({ "refused": "ask_not_withdrawn", "task": key, "why": why }))
        };
        if !holds {
            let holder = if holder.is_empty() {
                "no session"
            } else {
                holder
            };
            let writer = if self.session.is_empty() {
                "this writer"
            } else {
                &self.session
            };
            return Err(not_withdrawn(format!(
                "only the session holding {key} withdraws its ask: it is held by {holder}, not by {writer}"
            )));
        }
        let Some(working) = &self.lanes.working else {
            return Err(refused(
                json!({ "refused": "no_park_lane", "task": key, "reason": "operator" }),
            ));
        };
        // the actor's stuck mark holds its own ask; only one for a holder that made no progress is its holder's to drop
        let stuck = truthy_field(parking.record, "stuck");
        let asked = stuck.map_or_else(
            || truthy_field(parking.record, "ask"),
            |mark| Some(&mark["ask"]),
        );
        let open = asked.filter(|ask| answer_of(parking.record, ask).is_none());
        if open.is_some() && stuck.is_some_and(|mark| !no_progress(mark)) {
            return Err(not_withdrawn(
                "the task actor raised its question, which only the operator answers".to_owned(),
            ));
        }
        if open.is_none() {
            return Err(not_withdrawn(
                "it holds no open ask: none is stored, or the operator answered it".to_owned(),
            ));
        }
        let why = match self.comment.trim() {
            "" => "the question is moot",
            comment => comment,
        };
        let said = format!("Session {} withdrew its ask: {why}", self.session);
        planned.request("move", &self.by, &said, Some(working));
        planned.comment = said;
        planned.changes.insert("ask".to_owned(), Value::Null);
        planned.withdraw_ask = true;
        Ok(())
    }

    /// Drop the milestone wait a new wait is past; one that still blocks the task stays beside it.
    fn past_milestone(&self, parking: &Parking, planned: &mut Planned) -> Result<(), Halt> {
        let milestone = items(parking.record, "startCriteria")
            .iter()
            .find(|entry| entry["kind"] == criteria_kind::MILESTONE)
            .map(|entry| text(entry, "subject"));
        if let Some(milestone) = milestone {
            if self.lanes.waiting.as_deref() == Some(parking.state) {
                return Ok(());
            }
            if self.lanes.attention.as_deref() == Some(parking.state)
                && unfinished_beside(parking, milestone, self.lanes.resting.as_deref())?
            {
                return Ok(());
            }
        }
        planned.drop_waits.push(criteria_kind::MILESTONE.to_owned());
        Ok(())
    }

    /// Drop the reason a new wait is past; a question that outlives the wait stays stored beside it.
    fn past_reason(&self, parking: &Parking, planned: &mut Planned) -> Result<(), Halt> {
        let kept = self.lanes.attention.as_deref() == Some(parking.state)
            && self.outlives_wait(parking)?;
        if !kept {
            planned.without_reason(parking.record);
        }
        Ok(())
    }

    /// Whether the unanswered question of a task in Needs attention stays stored through a wait on what the value
    /// names: a session's or the operator's does, and the actor's own on a holder that made no progress; another of the
    /// actor's only when every task named is a `blocker`, which fixes a board fault, and never through an event.
    fn outlives_wait(&self, parking: &Parking) -> Result<bool, Halt> {
        let Some(stored) = truthy_field(parking.record, "ask") else {
            return Ok(false);
        };
        if answer_of(parking.record, stored).is_some() {
            return Ok(false);
        }
        let Some(stuck) = truthy_field(parking.record, "stuck") else {
            return Ok(true);
        };
        if no_progress(stuck) {
            return Ok(true);
        }
        if matches!(self.reason, Reason::Until) {
            return Ok(false);
        }
        for name in self
            .value
            .as_array()
            .into_iter()
            .flatten()
            .filter_map(Value::as_str)
        {
            let name = name
                .trim()
                .split_once('#')
                .map_or(name.trim(), |(task, _)| task);
            if !blocker(parking.db, name)? {
                return Ok(false);
            }
        }
        Ok(true)
    }
}

impl Planned {
    fn request(&mut self, kind: &str, by: &str, reason: &str, lane: Option<&str>) {
        let mut payload = json!({ "kind": kind, "by": by, "reason": reason });
        if let Some(lane) = lane {
            payload["lane"] = json!(lane);
        }
        self.before["requested"] = payload.clone();
        self.events.push(("LaneRequested".to_owned(), payload));
    }

    /// Set the list `field` to what the task holds and then what `added` brings, each once.
    fn kept(&mut self, record: &Map<String, Value>, field: &str, added: Vec<String>) {
        let mut listed: Vec<Value> = items(record, field).to_vec();
        for name in added {
            let name = Value::String(name);
            if !listed.contains(&name) {
                listed.push(name);
            }
        }
        self.changes.insert(field.to_owned(), Value::Array(listed));
    }

    /// Empty the stored ask, so a request that leaves the task in its lane leaves no reason the board's rules refuse.
    fn without_reason(&mut self, record: &Map<String, Value>) {
        if truthy_field(record, "ask").is_some() {
            self.changes.insert("ask".to_owned(), Value::Null);
        }
    }
}

/// Whether the milestone `key` has an unfinished task beside the one parked.
fn unfinished_beside(parking: &Parking, key: &str, resting: Option<&str>) -> Result<bool, Halt> {
    let query = format!(
        "SELECT EXISTS (SELECT 1 FROM tasks t JOIN milestones m ON m.id = t.milestone_id \
         LEFT JOIN machine_states s ON s.id = (SELECT state_id FROM task_lanes WHERE task_id = t.id) WHERE lower(m.key) = lower(?1) AND t.id != ?2 \
         AND NOT {} AND coalesce(s.key, '') != coalesce(?3, ''))",
        board::ARCHIVED
    );
    let found = parking.db.query_row(
        &query,
        bound![key, parking.id, resting.map(str::to_owned)],
        |row| row.get(0),
    )?;
    Ok(found)
}

/// Whether the task `name` carries the `blocker` label.
fn blocker(db: &dyn Store, name: &str) -> Result<bool, Halt> {
    let Some(id) = board::found(db, name)? else {
        return Ok(false);
    };
    let labelled = db.query_row(
        "SELECT EXISTS (SELECT 1 FROM tasks t, json_each(t.labels) l WHERE t.id = ?1 AND l.value = 'blocker')",
        bound![id],
        |row| row.get(0),
    )?;
    Ok(labelled)
}

/// Refuse a wait on the merge of a pull request that is the task's own work: each it `delivers`, else, on a task held
/// from done until its merge, each it `cites` that no other open task delivers.
fn own_merge(
    db: &dyn Store,
    id: &str,
    key: &str,
    awaits_merge: bool,
    subjects: &[String],
) -> Result<(), Halt> {
    let mut merges: Vec<u64> = subjects
        .iter()
        .filter_map(|subject| {
            let parts: Vec<&str> = subject.split('.').collect();
            (parts.len() == 5 && parts[2] == "pr" && parts[4] == "merged")
                .then(|| parts[3].parse().ok())
                .flatten()
        })
        .collect();
    if merges.is_empty() {
        return Ok(());
    }
    let linked = |role: &str| {
        db.query_map(
            "SELECT ref FROM task_links WHERE task_id = ?1 AND role = ?2 ORDER BY at",
            bound![id, role],
            |row| row.get::<String>(0),
        )
    };
    let mut work = linked(link_role::DELIVERS)?;
    if work.is_empty() && awaits_merge {
        let elsewhere = format!(
            "SELECT EXISTS (SELECT 1 FROM task_links l JOIN tasks t ON t.id = l.task_id \
             WHERE l.ref = ?1 AND l.role = '{}' AND t.archived_on IS NULL \
             AND NOT coalesce((SELECT state_id FROM task_lanes WHERE task_id = t.id) IN ({}), 0))",
            link_role::DELIVERS,
            board::END_STATE_IDS
        );
        for cited in linked(link_role::CITES)? {
            let taken: bool = db.query_row(&elsewhere, bound![cited], |row| row.get(0))?;
            if !taken {
                work.push(cited);
            }
        }
    }
    let numbers: Vec<u64> = work
        .iter()
        .filter(|linked| linked.starts_with("change:"))
        .filter_map(|linked| linked.rsplit(':').next()?.parse().ok())
        .collect();
    merges.sort_unstable();
    match merges.into_iter().find(|number| numbers.contains(number)) {
        Some(number) => Err(refused(
            json!({ "refused": "own_pull_merge", "task": key, "number": number }),
        )),
        None => Ok(()),
    }
}
