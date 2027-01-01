//! What a task write must pass before it lands: the board's own refusals, and its rules compiled from its policies'
//! bindings over the blocks it registers.

use std::cell::Cell;
use std::collections::HashMap;
use std::ptr;

use serde::{Deserialize, Serialize};
use serde_json::{Map, Value, json};
use starpulse_machine::guard::{Rule, RuleSet, refusing_and_warned};

use crate::edit::OPERATOR;
use crate::entry::{self, Effect};
use crate::holds::Holds;
use crate::refusal::{quoted, truthy};
use crate::rules::{BLOCKS, Board, Facts, Record, strip};
use crate::task_write::front_of;

pub(crate) const TASK_ACTOR: &str = "starpulse/task-actor";

/// What the caller's board declares, which no table holds.
#[derive(Clone, Default, Deserialize)]
#[serde(default, deny_unknown_fields)]
pub struct Config {
    /// The key of the state each name (label, alias or key, lower case) spells.
    pub(crate) names: HashMap<String, String>,
    /// The status each state key is spelled as.
    pub(crate) statuses: HashMap<String, String>,
    pub(crate) done: Option<String>,
    /// The lane a finished task is settled in.
    pub(crate) final_lane: Option<String>,
    pub(crate) waiting: Option<String>,
    pub(crate) attention: Option<String>,
    ready: String,
    entry: Vec<Effect>,
    pub matrix: Value,
    /// The opening of the criterion an operator's render approval is checked as; empty when the board has none.
    pub render_approval: String,
    warn_actors: Vec<String>,
    /// Judge the task actor by the rules too: a verdict to be read, never landed.
    pub(crate) audit: bool,
    /// Skip the rules of a task staying in its lane: the write takes it out of the lane.
    leaving: bool,
}

impl Config {
    /// The key of the state `name` spells, else `name` itself, in any case.
    #[must_use]
    pub fn key_of(&self, name: &str) -> String {
        let spelled = strip(name).to_lowercase();
        self.names.get(&spelled).cloned().unwrap_or(spelled)
    }

    /// Whether `status` spells the lane where a task waits.
    #[must_use]
    pub fn is_waiting(&self, status: &str) -> bool {
        self.waiting.as_deref() == Some(self.key_of(status).as_str())
    }

    /// `front` once the effects of the lane it enters from `earlier` (none for a create) have filled it.
    #[must_use]
    pub fn entered(
        &self,
        front: &Map<String, Value>,
        earlier: Option<&Map<String, Value>>,
        criteria: Option<&[Value]>,
    ) -> Map<String, Value> {
        let key = |name: &str| self.key_of(name);
        entry::entered(
            &self.entry,
            &self.matrix,
            &self.render_approval,
            front,
            earlier,
            &key,
            criteria,
        )
    }
}

/// The blocks of one write, as a rule reads them.
fn facts<'f, 'r>(
    config: &'f Config,
    record: &'f Record<'r>,
    board: &'f dyn Board,
    holds: &'f Holds,
) -> Facts<'f, 'r> {
    let done = config.done.as_deref().unwrap_or_default();
    Facts {
        record,
        board,
        done,
        holds,
    }
}

fn state(record: &Record, board: &dyn Board) -> String {
    let status = record.front.get("status").filter(|status| truthy(status));
    board.key_of(status.and_then(Value::as_str).unwrap_or_default())
}

/// A write's verdict, as `Written` says it.
#[derive(Debug, Default, Serialize)]
pub struct Verdict {
    pub ok: bool,
    pub message: String,
    pub skill: String,
    pub rule: String,
    pub warnings: Vec<String>,
}

impl Verdict {
    pub(crate) fn refused(message: String) -> Self {
        Self {
            message,
            ..Self::default()
        }
    }
}

/// The task a write replaces, or the one it leaves: its front matter with the typed fields, and its body.
pub struct Task {
    pub front: Map<String, Value>,
    pub body: String,
}

impl Task {
    fn record<'a>(&'a self, earlier: Option<&'a Record<'a>>) -> Record<'a> {
        Record {
            front: &self.front,
            body: &self.body,
            earlier,
        }
    }
}

/// The board as a standing verdict reads it: what another task, a pull request or a link would answer is left unread.
struct Unread<'a> {
    board: &'a dyn Board,
    read: Cell<bool>,
    trails: bool,
}

impl Unread<'_> {
    fn note(&self) {
        self.read.set(true);
    }
}

impl Board for Unread<'_> {
    fn state_of(&self, _task: &str) -> Option<String> {
        self.note();
        None
    }

    fn key_of(&self, name: &str) -> String {
        self.board.key_of(name)
    }

    fn listed(&self, field: &str) -> Vec<String> {
        self.board.listed(field)
    }

    fn archived(&self, _task: &str) -> bool {
        false
    }

    fn holders(&self, _field: &str, _value: &str) -> Vec<String> {
        Vec::new()
    }

    fn kind_of(&self, _task: &str) -> Option<String> {
        None
    }

    fn dependencies_of(&self, _ids: &[String]) -> HashMap<String, Vec<String>> {
        HashMap::new()
    }

    fn matrix(&self) -> &Value {
        &Value::Null
    }

    fn linked(&self, _uuid: &str) -> Vec<(String, String, i64)> {
        self.note();
        Vec::new()
    }

    fn result_of(&self, _uuid: &str, _repo: &str, _number: i64, _name: &str) -> Option<String> {
        self.note();
        None
    }

    fn pull_of(&self, _repo: &str, _number: i64) -> Option<Value> {
        self.note();
        None
    }

    fn trail_of(&self, machine: &str, task: &str) -> Vec<Value> {
        if self.trails {
            return self.board.trail_of(machine, task);
        }
        self.note();
        Vec::new()
    }
}

/// Whether each rule that reads no lane breaks for one task, by the rule's address: every lane of it shares the answer.
type Judged = HashMap<*const Rule, bool>;

/// A board's write rules, and the merge holds its policies declare beside them.
pub struct Rules {
    set: RuleSet,
    holds: Holds,
}

impl Rules {
    pub fn load(bindings: &[Value]) -> Result<Self, String> {
        Ok(Self {
            set: RuleSet::from_bindings(bindings, &BLOCKS)?,
            holds: Holds::load(bindings)?,
        })
    }

    /// Whether a policy holds the task of `record` from done until its work merges.
    #[must_use]
    pub fn awaits_merge(&self, record: &Map<String, Value>) -> bool {
        self.holds.awaits_merge(&front_of(record))
    }

    /// The rules that judge `actor`'s write of `after` over `before` (none for a create), in binding order.
    fn met<'rules: 'read, 'read>(
        &'rules self,
        before: Option<&Record>,
        after: &Record,
        actor: &'read str,
        board: &'read dyn Board,
    ) -> impl Iterator<Item = &'rules Rule> + 'read {
        let from = before.map(|before| state(before, board));
        let to = state(after, board);
        self.set.met(from, to, actor, |name| board.key_of(name))
    }

    /// The verdict on the write by `actor` from `earlier` (none for a create) to `after`, whose lane effects have run.
    pub(crate) fn verdict(
        &self,
        config: &Config,
        board: &dyn Board,
        earlier: Option<&Task>,
        after: &Task,
        frontmatter: &Map<String, Value>,
        actor: &str,
    ) -> Result<Verdict, String> {
        if let Some(refusal) = frozen_refusal(earlier, frontmatter, actor) {
            return Ok(Verdict::refused(refusal));
        }
        if let Some(refusal) = memory_refusal(earlier, frontmatter, actor) {
            return Ok(Verdict::refused(refusal));
        }
        let mut reasons = if config.audit {
            Vec::new()
        } else {
            unlisted(board, earlier, frontmatter)
        };
        if earlier.is_some() && !reasons.is_empty() {
            return Ok(Verdict::refused(reasons.remove(0)));
        }
        let mut warnings = Vec::new();
        if config.audit || actor != TASK_ACTOR {
            let before = earlier.map(|earlier| earlier.record(None));
            let record = after.record(before.as_ref());
            let mut broken = Vec::new();
            for rule in self.met(before.as_ref(), &record, actor, board) {
                if !(config.leaving && rule.staying)
                    && rule.breaks(&facts(config, &record, board, &self.holds))?
                {
                    broken.push(rule);
                }
            }
            let (refusing, warned) = refusing_and_warned(broken, &config.warn_actors, actor);
            if let Some(first) = refusing.first() {
                let also = if earlier.is_none() { refusing.len() } else { 1 };
                for rule in &refusing[..also] {
                    reasons.push(rule.reason.clone());
                }
                return Ok(Verdict {
                    message: reasons.join("\n"),
                    skill: first.skill.clone(),
                    rule: first.key(),
                    ..Verdict::default()
                });
            }
            for rule in warned {
                warnings.push(rule.reason.clone());
            }
        }
        if !reasons.is_empty() {
            return Ok(Verdict::refused(reasons.remove(0)));
        }
        let status = frontmatter
            .get("status")
            .and_then(Value::as_str)
            .unwrap_or_default();
        let staying = config.is_waiting(status);
        if staying && !config.ready.is_empty() && actor != TASK_ACTOR {
            let (released, _) =
                self.standing_verdict(config, board, after, &config.ready, TASK_ACTOR, None)?;
            // the task actor would never release it: a Waiting task nothing can ready is a stuck one
            if let Some(rule) = released.first() {
                return Ok(Verdict {
                    message: rule.reason.clone(),
                    skill: rule.skill.clone(),
                    rule: rule.key(),
                    ..Verdict::default()
                });
            }
        }
        Ok(Verdict {
            ok: true,
            warnings,
            ..Verdict::default()
        })
    }

    /// The rules that refuse, then those that warn, moving `task` to `lane` by `actor` whatever other tasks hold.
    /// A rule that reads a machine's trail is judged only with `judged`, which keeps the answers another lane shares.
    fn standing_verdict(
        &self,
        config: &Config,
        board: &dyn Board,
        task: &Task,
        lane: &str,
        actor: &str,
        mut judged: Option<&mut Judged>,
    ) -> Result<(Vec<&Rule>, Vec<&Rule>), String> {
        let unread = Unread {
            board,
            read: Cell::new(false),
            trails: judged.is_some(),
        };
        let mut moved = task.front.clone();
        moved.insert("status".to_owned(), Value::from(lane));
        let entered = Task {
            front: entry::entered(
                &config.entry,
                &config.matrix,
                &config.render_approval,
                &moved,
                Some(&task.front),
                &|name| config.key_of(name),
                None,
            ),
            body: task.body.clone(),
        };
        let before = task.record(None);
        let after = entered.record(Some(&before));
        if entered.front != moved {
            judged = None; // the lane changed more than the status, so no other lane shares an answer
        }
        let mut broken = Vec::new();
        for rule in self.met(Some(&before), &after, actor, &unread) {
            let mut shared = judged.as_deref_mut().filter(|_| !rule.reads_status());
            let known = shared
                .as_ref()
                .and_then(|held| held.get(&ptr::from_ref(rule)));
            let breaks = if let Some(&breaks) = known {
                breaks
            } else {
                unread.read.set(false);
                let breaks = rule.breaks(&facts(config, &after, &unread, &self.holds))?
                    && !unread.read.get();
                if let Some(held) = &mut shared {
                    held.insert(ptr::from_ref(rule), breaks);
                }
                breaks
            };
            if breaks {
                broken.push(rule);
            }
        }
        Ok(refusing_and_warned(broken, &config.warn_actors, actor))
    }

    /// For each of `lanes`, the move update of the board rule that refuses moving `task` there, null when none does: the
    /// verdict as an actor no rule exempts meets it, with that of each exempt or warned actor that differs.
    pub fn standings(
        &self,
        config: &Config,
        board: &dyn Board,
        task: &Task,
        lanes: &[String],
    ) -> Result<Map<String, Value>, String> {
        let mut judged = Judged::new();
        let mut standing = |lane: &String| {
            // judged once: an actor's verdict differs only by the rules that exempt or warn it
            let (every, _) =
                self.standing_verdict(config, board, task, lane, "", Some(&mut judged))?;
            let refused = self.set.move_update(&every, &config.warn_actors);
            Ok((lane.clone(), refused.unwrap_or_default()))
        };
        lanes.iter().map(&mut standing).collect()
    }

    /// The write of `after` over `earlier` by `actor`, once the effects of the lane it enters have run, with the task they leave.
    pub fn judge(
        &self,
        config: &Config,
        board: &dyn Board,
        earlier: Option<&Task>,
        mut after: Task,
        typed: &Map<String, Value>,
        actor: &str,
    ) -> Result<(Verdict, Task), String> {
        let criteria = typed.get("acceptance_criteria").and_then(Value::as_array);
        let frontmatter = entry::entered(
            &config.entry,
            &config.matrix,
            &config.render_approval,
            &after.front,
            earlier.map(|earlier| &earlier.front),
            &|name| config.key_of(name),
            Some(criteria.map_or(&[][..], Vec::as_slice)),
        );
        after.front.clone_from(&frontmatter);
        after.front.extend(typed.clone());
        let verdict = self.verdict(config, board, earlier, &after, &frontmatter, actor)?;
        Ok((verdict, after))
    }
}

/// Why each kind or type the write sets is none the owner lists. A write that leaves one alone is not refused for it,
/// and a board with no list takes any.
fn unlisted(board: &dyn Board, earlier: Option<&Task>, front: &Map<String, Value>) -> Vec<String> {
    let held = |front: &Map<String, Value>, field: &str| {
        let value = front.get(field).and_then(Value::as_str);
        value.unwrap_or_default().to_owned()
    };
    let refused = |field: &str| {
        let set = held(front, field);
        let was = earlier.map(|earlier| held(&earlier.front, field));
        if set.is_empty() || was.as_ref() == Some(&set) {
            return None;
        }
        let listed = board.listed(field);
        (!listed.is_empty() && !listed.contains(&set)).then(|| {
            format!(
                "{field} {} is not one of this board's {field}s: {}",
                quoted(&set),
                listed.join(", ")
            )
        })
    };
    ["kind", "type"].into_iter().filter_map(refused).collect()
}

/// Why the write of an existing task is refused for its memory: only the task actor writes `actorMemory`.
fn memory_refusal(
    earlier: Option<&Task>,
    front: &Map<String, Value>,
    actor: &str,
) -> Option<String> {
    let memory = |front: &Map<String, Value>| {
        front
            .get("actor_memory")
            .filter(|memory| truthy(memory))
            .cloned()
    };
    if actor == TASK_ACTOR || memory(front) == memory(&earlier?.front) {
        return None;
    }
    let task = front.get("id").and_then(Value::as_str).unwrap_or_default();
    Some(format!("{task}: only the task actor writes `actorMemory`."))
}

/// The session `by` names as `<harness>:<session>`.
pub(crate) fn session_of(by: &str) -> &str {
    by.split_once(':').map_or(by, |(_, session)| session)
}

/// Why `who` may not freeze `task`, none when they may: a freeze halts its `assignee`, who could never lift its own.
#[must_use]
pub fn freeze_refusal(task: &str, assignee: &str, who: &str) -> Option<String> {
    let holds = who != OPERATOR && !assignee.is_empty() && session_of(who) == assignee;
    holds.then(|| {
        format!(
            "{who} holds {task}, and a freeze halts the session that holds it, which could then never lift it. Park the task instead: `board_park` for a wait on a task or event, `board_ask` for a question to the operator"
        )
    })
}

/// Why `who` may not lift the freeze of `task` made by `by`, none when they may: the operator, the freezer and, for an
/// agent's freeze, anyone once the task never `started` or the freezing session is `gone`.
#[must_use]
pub fn unfreeze_refusal(
    task: &str,
    by: &str,
    who: &str,
    started: bool,
    gone: bool,
) -> Option<String> {
    let lifts = who == OPERATOR || who == by || (by != OPERATOR && (!started || gone));
    (!lifts).then(|| format!("{task} is frozen by {by}, and only they or the operator can lift it"))
}

/// Why a freeze refuses the write: a frozen task keeps its lane, and only the task actor writes `frozen`.
#[must_use]
pub fn frozen_refusal(
    earlier: Option<&Task>,
    front: &Map<String, Value>,
    actor: &str,
) -> Option<String> {
    let none = json!({});
    let frozen =
        |front: &Map<String, Value>| front.get("frozen").filter(|frozen| truthy(frozen)).cloned();
    let was = earlier
        .and_then(|earlier| frozen(&earlier.front))
        .unwrap_or_else(|| none.clone());
    let task = front.get("id").and_then(Value::as_str).unwrap_or_default();
    if frozen(front).unwrap_or_else(|| none.clone()) != was && actor != TASK_ACTOR {
        return Some(format!(
            "{task}: only the task actor writes `frozen`; record `board_freeze` and it carries it out."
        ));
    }
    let keyed = |front: &Map<String, Value>| {
        let status = front
            .get("status")
            .and_then(Value::as_str)
            .unwrap_or_default();
        strip(status).to_lowercase()
    };
    let earlier = earlier.filter(|_| was != none)?;
    (keyed(&earlier.front) != keyed(front)).then(|| {
        let said = |key: &str| was[key].as_str().unwrap_or_default().to_owned();
        format!(
            "{task} is frozen by {}: {}. Request an unfreeze first.",
            said("by"),
            said("reason")
        )
    })
}
