//! A write rule read from a policy's binding and judged: which writes of a lane meet it, and whether one that breaks it
//! refuses the write or only warns. What a rule reads is the caller's blocks.

use std::collections::BTreeSet;

use serde_json::{Map, Value, json};

use crate::{Field, Group, Subjects, rules, strip};

/// One compiled write rule.
pub struct Rule {
    /// Which binding it is a hook of: a write that meets several of one binding's hooks is refused by it once.
    binding: usize,
    to: Vec<String>,
    origin: Vec<String>,
    /// The write is refused when this holds.
    refused: Group,
    pub reason: String,
    pub skill: String,
    always: bool,
    /// The rule judges a task staying in its lane.
    pub staying: bool,
    created: bool,
    exempt: Vec<String>,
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
    fn judges(
        &self,
        from: Option<&str>,
        to: &str,
        actor: &str,
        key_of: impl Fn(&str) -> String,
    ) -> bool {
        let among = |names: &[String], state: &str| names.iter().any(|name| key_of(name) == state);
        !self.exempt.iter().any(|exempt| exempt == actor)
            && (self.to.is_empty() || among(&self.to, to))
            && (self.origin.is_empty() || from.is_some_and(|from| among(&self.origin, from)))
    }

    /// Whether the rule judges a move between lanes and no write that holds in every lane.
    fn moves(&self) -> bool {
        !(self.always || self.created || self.staying)
    }

    /// The rule's stable name, a slug of its reason.
    #[must_use]
    pub fn key(&self) -> String {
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

    /// Whether the rule's condition reads the state the write leaves the task in.
    #[must_use]
    pub fn reads_status(&self) -> bool {
        let status = |(subject, field): &Field| subject == "task" && field == "status";
        self.refused.reads().iter().any(status)
    }

    /// Whether the rule refuses the write `subjects` reads.
    ///
    /// # Errors
    ///
    /// Why it could not be judged: a read that failed or a pattern that gave up.
    pub fn breaks<S: Subjects + ?Sized>(&self, subjects: &S) -> Result<bool, String> {
        self.refused.holds(subjects)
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
    let chosen = [hook["write"] == true, hook["create"] == true, moves];
    let loose = hook.get("while").is_some() && hook.get("to").is_none();
    if scoped && (chosen.into_iter().filter(|chosen| *chosen).count() != 1 || loose) {
        return Err(format!(
            "{place}: `on` is `write = true` alone, `create = true` alone, or `to` and/or `from` (`while` with `to`)"
        ));
    }
    Ok(())
}

fn rule<R>(
    binding: &Value,
    hook: &Value,
    number: usize,
    blocks: &[(&str, R)],
) -> Result<Rule, String> {
    let place = format!("board: guards[{number}]");
    let refuse = &binding["refuse"];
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
    let refused = rules::condition(blocks, &binding["condition"], &format!("{place}.condition"))?;
    Ok(Rule {
        binding: number,
        to: states(hook, "to", &place)?,
        origin: states(hook, "from", &place)?,
        refused,
        reason: reason.to_owned(),
        skill: refuse["skill"].as_str().unwrap_or_default().to_owned(),
        always: !scoped || hook["write"] == true,
        staying: hook["while"] == true,
        created: hook["create"] == true,
        exempt,
    })
}

/// The hooks `binding` names: its `hook` and each further one its `also` holds.
pub fn hooks(binding: &Value) -> impl Iterator<Item = &Value> {
    let also = binding["also"].as_array().into_iter().flatten();
    std::iter::once(&binding["hook"]).chain(also)
}

/// A policy's write rules, grouped by the trigger that meets them.
pub struct RuleSet {
    /// In binding order.
    rules: Vec<Rule>,
    /// The places in `rules` each `Trigger` meets, in binding order.
    triggered: [Vec<usize>; 3],
}

impl RuleSet {
    /// The write rules of `bindings`, one for each write hook a refusing binding names, each condition reading the
    /// subjects `blocks` registers.
    ///
    /// # Errors
    ///
    /// Why a binding is no write rule.
    pub fn from_bindings<R>(bindings: &[Value], blocks: &[(&str, R)]) -> Result<Self, String> {
        let writes = |hook: &&Value| hook["point"] == "write";
        let refusing = bindings.iter().filter(|binding| {
            binding.get("refuse").is_some() && hooks(binding).any(|hook| writes(&hook))
        });
        let mut rules = Vec::new();
        for (number, binding) in refusing.enumerate() {
            for hook in hooks(binding).filter(writes) {
                rules.push(rule(binding, hook, number, blocks)?);
            }
        }
        let triggered = [Trigger::Create, Trigger::Move, Trigger::Stay].map(|trigger| {
            let met = rules.iter().enumerate();
            met.filter(|(_, rule)| rule.triggered_by(trigger))
                .map(|(place, _)| place)
                .collect()
        });
        Ok(Self { rules, triggered })
    }

    /// The rules that judge `actor`'s write from the lane `from` (none for a create) to the lane `to`, in binding
    /// order; `key_of` gives the lane a rule's name spells.
    pub fn met<'rules: 'read, 'read>(
        &'rules self,
        from: Option<String>,
        to: String,
        actor: &'read str,
        key_of: impl Fn(&str) -> String + 'read,
    ) -> impl Iterator<Item = &'rules Rule> + 'read {
        let trigger = match &from {
            None => Trigger::Create,
            Some(from) if *from == to => Trigger::Stay,
            Some(_) => Trigger::Move,
        };
        self.triggered[trigger as usize]
            .iter()
            .map(|&place| &self.rules[place])
            .filter(move |rule| rule.judges(from.as_deref(), &to, actor, &key_of))
    }

    /// The move update the refusing of the `broken` rules gives, None when none refuses: the verdict as an actor no
    /// rule exempts meets it, with that of each exempt or warned actor that differs.
    #[must_use]
    pub fn move_update(&self, broken: &[&Rule], warn_actors: &[String]) -> Option<Value> {
        let verdict = |actor: &str| {
            let met = broken
                .iter()
                .copied()
                .filter(|rule| !rule.exempt.iter().any(|exempt| exempt == actor))
                .collect();
            let (refusing, warned) = refusing_and_warned(met, warn_actors, actor);
            let broken = refusing.first();
            let mut found = Map::new();
            found.insert("allowed".to_owned(), Value::from(broken.is_none()));
            let reason = broken.map(|rule| rule.reason.clone());
            found.insert("reason".to_owned(), Value::from(reason.unwrap_or_default()));
            let skill = broken.map_or("", |rule| rule.skill.as_str());
            found.insert("skill".to_owned(), Value::from(skill));
            if !warned.is_empty() {
                let warnings = warned
                    .iter()
                    .map(|rule| json!({ "reason": rule.reason, "skill": rule.skill }))
                    .collect::<Vec<_>>();
                found.insert("warnings".to_owned(), Value::from(warnings));
            }
            found
        };
        let own = verdict("");
        if own["allowed"] == true {
            return None;
        }
        let named: BTreeSet<&String> = self
            .rules
            .iter()
            .flat_map(|rule| &rule.exempt)
            .chain(warn_actors)
            .collect();
        let mut apart = Map::new();
        for actor in named {
            let found = verdict(actor);
            if found != own {
                apart.insert(actor.clone(), Value::Object(found));
            }
        }
        let mut own = own;
        own.insert("actors".to_owned(), Value::Object(apart));
        Some(Value::Object(own))
    }
}

/// The `broken` rules as `actor` meets them, the refusing then the warned: a warned actor is refused by the rules that
/// hold on every write and warned by those of lane entry or exit. Each binding is among them once, refusing if any of its
/// rules does.
#[must_use]
pub fn refusing_and_warned<'a>(
    broken: Vec<&'a Rule>,
    warn_actors: &[String],
    actor: &str,
) -> (Vec<&'a Rule>, Vec<&'a Rule>) {
    let (mut warned, mut refusing): (Vec<_>, Vec<_>) =
        if warn_actors.iter().any(|warned| warned == actor) {
            broken.into_iter().partition(|rule| rule.moves())
        } else {
            (Vec::new(), broken)
        };
    let mut seen = BTreeSet::new();
    refusing.retain(|rule| seen.insert(rule.binding));
    warned.retain(|rule| seen.insert(rule.binding));
    (refusing, warned)
}
