//! What a task write must pass before it lands, under a board's rules compiled from its
//! policies' bindings.

use std::cell::Cell;
use std::collections::{BTreeSet, HashMap};

use serde::{Deserialize, Serialize};
use serde_json::{Map, Value, json};

use crate::entry::{self, Effect};
use crate::refusal::{quoted, truthy};
use crate::rules::{self, Board, Explain, Primitive, Record, strip};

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
    warn_actors: Vec<String>,
    /// Judge the task actor by the rules too: a verdict to be read, never landed.
    audit: bool,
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
        entry::entered(&self.entry, &self.matrix, front, earlier, &key, criteria)
    }
}

#[expect(
    clippy::struct_excessive_bools,
    reason = "each is a key of the binding's hook"
)]
struct Rule {
    to: Vec<String>,
    origin: Vec<String>,
    require: Primitive,
    explain: Option<Explain>,
    readable: bool,
    reason: String,
    skill: String,
    always: bool,
    staying: bool,
    created: bool,
    exempt: Vec<String>,
}

fn state(record: &Record, board: &dyn Board) -> String {
    let status = record.front.get("status").filter(|status| truthy(status));
    board.key_of(status.and_then(Value::as_str).unwrap_or_default())
}

/// What a write does to a task's lane, which picks the rules it can meet.
#[derive(Clone, Copy)]
enum Trigger {
    Create,
    Move,
    Stay,
}

impl Rule {
    /// Whether a write of `trigger` can meet the rule.
    fn triggered_by(&self, trigger: Trigger) -> bool {
        self.always
            || match trigger {
                Trigger::Create => self.origin.is_empty(),
                Trigger::Move => !self.created,
                Trigger::Stay => self.staying,
            }
    }

    /// Whether the rule judges `actor`'s write from the lane `from` (none for a create) to the lane `to`.
    fn judges(&self, from: Option<&str>, to: &str, actor: &str, board: &dyn Board) -> bool {
        let among =
            |names: &[String], state: &str| names.iter().any(|name| board.key_of(name) == state);
        !self.exempt.iter().any(|exempt| exempt == actor)
            && (self.to.is_empty() || among(&self.to, to))
            && (self.origin.is_empty() || from.is_some_and(|from| among(&self.origin, from)))
    }

    /// Whether the rule judges a move between lanes and no write that holds in every lane.
    fn moves(&self) -> bool {
        !(self.always || self.created || self.staying)
    }

    /// The rule's stable name, a slug of its reason.
    fn key(&self) -> String {
        let mut slug = String::new();
        for letter in self.reason.to_lowercase().chars() {
            if letter.is_ascii_lowercase() || letter.is_ascii_digit() {
                slug.push(letter);
            } else if !slug.ends_with('_') {
                slug.push('_');
            }
        }
        slug.trim_matches('_').chars().take(64).collect()
    }

    fn explain(&self, record: &Record) -> Result<String, String> {
        let found = self
            .explain
            .as_ref()
            .map(|explain| explain(record))
            .transpose()?;
        Ok(match found.filter(|found| !found.is_empty()) {
            Some(found) => format!("{}: {found}", self.reason),
            None => self.reason.clone(),
        })
    }
}

/// The names `value` lists, one name standing alone; None when one of them is no name.
fn names(value: &Value) -> Option<Vec<String>> {
    let items = match value {
        Value::Array(items) => items,
        one => std::slice::from_ref(one),
    };
    items
        .iter()
        .map(|item| {
            let name = strip(item.as_str()?);
            (!name.is_empty()).then(|| name.to_owned())
        })
        .collect()
}

/// The states `hook` names under `key`: none without the key, else at least one.
fn states(hook: &Value, key: &str, place: &str) -> Result<Vec<String>, String> {
    let Some(value) = hook.get(key) else {
        return Ok(Vec::new());
    };
    names(value)
        .filter(|named| !named.is_empty())
        .ok_or_else(|| format!("{place}.on.{key}: expected a state name or a list of them"))
}

/// Refuses a hook with an unknown key, a flag that is no boolean, more than one scope or none, or `while` without
/// `to`; a bare point is every write.
fn scope(hook: &Value, scoped: bool, place: &str) -> Result<(), String> {
    const KEYS: [&str; 6] = ["point", "to", "from", "while", "write", "create"];
    let keys = hook.as_object().into_iter().flat_map(Map::keys);
    let unknown = keys.into_iter().any(|key| !KEYS.contains(&key.as_str()));
    let flag = |key: &str| hook.get(key).is_none_or(Value::is_boolean);
    if unknown || !flag("write") || !flag("create") {
        return Err(format!(
            "{place}: `on` takes `to`, `from` and `while`, or `write`, or `create`"
        ));
    }
    if !flag("while") {
        return Err(format!("{place}: `on.while` must be true or false"));
    }
    let moves = hook.get("to").is_some() || hook.get("from").is_some();
    let chosen = [truthy(&hook["write"]), truthy(&hook["create"]), moves];
    let loose = hook.get("while").is_some() && hook.get("to").is_none();
    if scoped && (chosen.into_iter().filter(|chosen| *chosen).count() != 1 || loose) {
        return Err(format!(
            "{place}: `on` is `write = true` alone, `create = true` alone, or `to` and/or `from` (`while` with `to`)"
        ));
    }
    Ok(())
}

fn rule(binding: &Value, number: usize) -> Result<Rule, String> {
    let place = format!("board: guards[{number}]");
    let (hook, refuse) = (&binding["hook"], &binding["refuse"]);
    let condition = &binding["condition"];
    // `x` for a condition `none_of: [x]`, else its negation
    let require = match condition["none_of"].as_array().map(Vec::as_slice) {
        Some([inner]) => inner.clone(),
        _ => json!({ "none_of": [condition] }),
    };
    let reason = refuse["reason"].as_str().map(strip).unwrap_or_default();
    if reason.is_empty() {
        return Err(format!(
            "{place}: needs a `reason`, the refusal text both the CLI and the page show"
        ));
    }
    let scoped = hook
        .as_object()
        .is_some_and(|hook| hook.keys().any(|key| key != "point"));
    scope(hook, scoped, &place)?;
    let exempt = refuse
        .get("unless_actor")
        .map_or_else(|| Some(Vec::new()), names);
    let exempt = exempt.ok_or_else(|| {
        format!(
            "{place}.unless_actor: expected a list of actors (`operator`, `agent`, `<instance>/<workflow>`)"
        )
    })?;
    let at = format!("{place}.require");
    Ok(Rule {
        to: states(hook, "to", &place)?,
        origin: states(hook, "from", &place)?,
        require: rules::primitive(&require, &at)?,
        explain: rules::explainer(&require, &at)?,
        readable: require.get("readable").is_some(),
        reason: reason.to_owned(),
        skill: refuse["skill"].as_str().unwrap_or_default().to_owned(),
        always: !scoped || truthy(&hook["write"]),
        staying: truthy(&hook["while"]),
        created: truthy(&hook["create"]),
        exempt,
    })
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

/// A board's write rules, grouped by the trigger that meets them.
pub struct Rules {
    /// In binding order.
    rules: Vec<Rule>,
    /// The places in `rules` each `Trigger` meets, in binding order.
    triggered: [Vec<usize>; 3],
}

impl Rules {
    pub fn load(bindings: &[Value]) -> Result<Self, String> {
        let rules = bindings
            .iter()
            .filter(|binding| {
                binding["hook"]["point"] == "write" && binding.get("refuse").is_some()
            })
            .enumerate()
            .map(|(number, binding)| rule(binding, number))
            .collect::<Result<Vec<_>, _>>()?;
        let triggered = [Trigger::Create, Trigger::Move, Trigger::Stay].map(|trigger| {
            let met = rules.iter().enumerate();
            met.filter(|(_, rule)| rule.triggered_by(trigger))
                .map(|(place, _)| place)
                .collect()
        });
        Ok(Self { rules, triggered })
    }

    /// The rules that judge `actor`'s write of `after` over `before` (none for a create), in binding order.
    fn met<'a>(
        &'a self,
        before: Option<&Record>,
        after: &Record,
        actor: &str,
        board: &dyn Board,
    ) -> impl Iterator<Item = &'a Rule> {
        let from = before.map(|before| state(before, board));
        let to = state(after, board);
        let trigger = match &from {
            None => Trigger::Create,
            Some(from) if *from == to => Trigger::Stay,
            Some(_) => Trigger::Move,
        };
        self.triggered[trigger as usize]
            .iter()
            .map(|&place| &self.rules[place])
            .filter(move |rule| rule.judges(from.as_deref(), &to, actor, board))
    }

    /// The `broken` rules as `actor` meets them: the first refuses, or for a warned actor the first that holds on every
    /// write refuses and the rules of lane entry or exit are warned. The refusing rules after the first are `also`.
    fn split<'a>(
        broken: Vec<&'a Rule>,
        config: &Config,
        actor: &str,
    ) -> (Vec<&'a Rule>, Vec<&'a Rule>) {
        if config.warn_actors.iter().any(|warned| warned == actor) {
            let (warned, refusing) = broken.into_iter().partition(|rule| rule.moves());
            (refusing, warned)
        } else {
            (broken, Vec::new())
        }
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
                if !(config.leaving && rule.staying || (rule.require)(&record, board)?) {
                    broken.push(rule);
                }
            }
            let (refusing, warned) = Self::split(broken, config, actor);
            if let Some(first) = refusing.first() {
                let also = if earlier.is_none() { refusing.len() } else { 1 };
                for rule in &refusing[..also] {
                    reasons.push(rule.explain(&record)?);
                }
                return Ok(Verdict {
                    message: reasons.join("\n"),
                    skill: first.skill.clone(),
                    rule: first.key(),
                    ..Verdict::default()
                });
            }
            for rule in warned {
                warnings.push(rule.explain(&record)?);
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
                self.standing_verdict(config, board, after, &config.ready, TASK_ACTOR, false)?;
            // the task actor would never release it: a Waiting task nothing can ready is a stuck one
            if let Some(rule) = released.first() {
                return Ok(Verdict {
                    message: rule.explain(&after.record(None))?,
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
    /// A rule that reads a machine's trail is judged only with `trails`.
    fn standing_verdict(
        &self,
        config: &Config,
        board: &dyn Board,
        task: &Task,
        lane: &str,
        actor: &str,
        trails: bool,
    ) -> Result<(Vec<&Rule>, Vec<&Rule>), String> {
        let unread = Unread {
            board,
            read: Cell::new(false),
            trails,
        };
        let mut moved = task.front.clone();
        moved.insert("status".to_owned(), Value::from(lane));
        let entered = Task {
            front: entry::entered(
                &config.entry,
                &config.matrix,
                &moved,
                Some(&task.front),
                &|name| config.key_of(name),
                None,
            ),
            body: task.body.clone(),
        };
        let before = task.record(None);
        let after = entered.record(Some(&before));
        let mut broken = Vec::new();
        for rule in self.met(Some(&before), &after, actor, &unread) {
            unread.read.set(false);
            if !(rule.require)(&after, &unread)? && !unread.read.get() {
                broken.push(rule);
            }
        }
        Ok(Self::split(broken, config, actor))
    }

    /// The move update of the board rule that refuses moving `task` to `lane`, or None when none does: the verdict as an
    /// actor no rule exempts meets it, with that of each exempt or warned actor that differs.
    pub fn standing(
        &self,
        config: &Config,
        board: &dyn Board,
        task: &Task,
        lane: &str,
    ) -> Result<Option<Value>, String> {
        let record = task.record(None);
        // judged once: an actor's verdict differs only by the rules that exempt or warn it
        let (every, _) = self.standing_verdict(config, board, task, lane, "", true)?;
        let verdict = |actor: &str| -> Result<Map<String, Value>, String> {
            let met = every
                .iter()
                .copied()
                .filter(|rule| !rule.exempt.iter().any(|exempt| exempt == actor))
                .collect();
            let (refusing, warned) = Self::split(met, config, actor);
            let broken = refusing.first();
            let mut found = Map::new();
            found.insert("allowed".to_owned(), Value::from(broken.is_none()));
            let reason = broken.map(|rule| rule.explain(&record)).transpose()?;
            found.insert("reason".to_owned(), Value::from(reason.unwrap_or_default()));
            let skill = broken.map_or("", |rule| rule.skill.as_str());
            found.insert("skill".to_owned(), Value::from(skill));
            if !warned.is_empty() {
                let warnings = warned
                    .iter()
                    .map(|rule| {
                        Ok(json!({ "reason": rule.explain(&record)?, "skill": rule.skill }))
                    })
                    .collect::<Result<Vec<_>, String>>()?;
                found.insert("warnings".to_owned(), Value::from(warnings));
            }
            Ok(found)
        };
        let own = verdict("")?;
        if own["allowed"] == true {
            return Ok(None);
        }
        let named: BTreeSet<&String> = self
            .rules
            .iter()
            .flat_map(|rule| &rule.exempt)
            .chain(&config.warn_actors)
            .collect();
        let mut apart = Map::new();
        for actor in named {
            let found = verdict(actor)?;
            if found != own {
                apart.insert(actor.clone(), Value::Object(found));
            }
        }
        let mut own = own;
        own.insert("actors".to_owned(), Value::Object(apart));
        Ok(Some(Value::Object(own)))
    }

    /// What the first `readable` rule finds broken in `task`'s description, or "" when each reads well.
    pub fn readable(&self, task: &Task) -> Result<String, String> {
        let record = task.record(None);
        for explain in self
            .rules
            .iter()
            .filter(|rule| rule.readable)
            .filter_map(|rule| rule.explain.as_ref())
        {
            let found = explain(&record)?;
            if !found.is_empty() {
                return Ok(found);
            }
        }
        Ok(String::new())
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
