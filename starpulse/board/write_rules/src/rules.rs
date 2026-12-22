//! A board policy's guard primitives, compiled from its bindings; each gives the verdict `starpulse.board.model.rules`
//! gives the same record, and a primitive it cannot read is refused with the same reason (a bad pattern's text is the
//! engine's own).

use std::collections::{HashMap, HashSet};

use serde_json::{Map, Number, Value};

use crate::pattern::Pattern;
use crate::readable;
use crate::refusal::{quoted, repr, truthy};

/// A task as a write leaves it, and as it was before, none for a create.
pub struct Record<'a> {
    pub front: &'a Map<String, Value>,
    /// The Markdown body, which only `readable` reads.
    pub body: &'a str,
    pub earlier: Option<&'a Record<'a>>,
}

/// What a primitive reads beyond the record.
pub trait Board {
    /// The key of the state of another task, none when the board has no such task.
    fn state_of(&self, task: &str) -> Option<String>;
    /// The key of the state a name spells.
    fn key_of(&self, name: &str) -> String;
    fn archived(&self, task: &str) -> bool;
    /// The open tasks whose `field` holds `value`.
    fn holders(&self, field: &str, value: &str) -> Vec<String>;
    /// The `dependencies` of each task of `ids` the board has.
    fn dependencies_of(&self, ids: &[String]) -> HashMap<String, Vec<String>>;
    fn matrix(&self) -> &Value;
    /// The task's pull request links, as `(role, repository, number)`.
    fn linked(&self, uuid: &str) -> Vec<(String, String, i64)>;
    fn pull_of(&self, repo: &str, number: i64) -> Option<Value>;
    fn trail_of(&self, machine: &str, task: &str) -> Vec<Value>;
}

/// Whether the record satisfies it, or why that could not be judged.
pub(crate) type Primitive = Box<dyn Fn(&Record, &dyn Board) -> Result<bool, String> + Send + Sync>;

const COMBINATORS: [&str; 4] = ["all_of", "any_of", "exactly_one", "none_of"];
/// Python's kinds in its order, which the refusal of an unknown one lists.
const KINDS: [&str; 24] = [
    "field",
    "label",
    "dependencies",
    "unique",
    "acyclic",
    "unchanged",
    "no_more",
    "names_ids",
    "retained",
    "no_implied_dependency",
    "no_added_dependency",
    "pull_proof",
    "matrix_profile",
    "readable",
    "archive_cited",
    "qa_verdict",
    "pulls_ready",
    "pulls_linked",
    "pulls_failing",
    "pulls_merged",
    "pulls_ended",
    "pulls_clear",
    "lens_verdict",
    "pulls_changed",
];
const WAITS: [&str; 2] = ["event", "milestone"];
/// The fields a label names by its prefix, each with its allowed values.
const LABELLED: [(&str, &[&str]); 2] = [
    (
        "kind",
        &[
            "mechanical",
            "execute",
            "diagnose",
            "decide",
            "spike",
            "one-off",
            "docs",
        ],
    ),
    ("size", &["1", "2", "3", "5", "8"]),
];
const RENDER_APPROVAL: &str = "operator approved the render:";

/// What the task of each write rule of a policy's `bindings` must satisfy, in binding order.
pub fn load(bindings: &[Value]) -> Result<Vec<Primitive>, String> {
    bindings
        .iter()
        .filter(|binding| binding["hook"]["point"] == "write" && binding.get("refuse").is_some())
        .enumerate()
        .map(|(number, binding)| {
            let refused = &binding["condition"];
            // `x` for a condition `none_of: [x]`, else its negation
            let require = match refused["none_of"].as_array().map(Vec::as_slice) {
                Some([inner]) => inner.clone(),
                _ => serde_json::json!({ "none_of": [refused] }),
            };
            primitive(&require, &format!("board: guards[{number}].require"))
        })
        .collect()
}

pub(crate) fn primitive(spec: &Value, place: &str) -> Result<Primitive, String> {
    let named = || {
        [&KINDS[..], &["before"], &COMBINATORS[..]]
            .concat()
            .join(", ")
    };
    let one = spec.as_object().filter(|table| table.len() == 1);
    let Some((kind, body)) = one.and_then(|table| table.iter().next()) else {
        return Err(format!(
            "{place}: a primitive is one key naming its kind: {}",
            named()
        ));
    };
    let here = format!("{place}.{kind}");
    if kind == "before" {
        let earlier = primitive(body, &here)?;
        return Ok(Box::new(move |record, board| {
            record
                .earlier
                .map_or(Ok(true), |before| earlier(before, board))
        }));
    }
    if COMBINATORS.contains(&kind.as_str()) {
        let Some(items) = body.as_array().filter(|items| !items.is_empty()) else {
            return Err(format!(
                "{here}: {kind} takes a non-empty list of primitives"
            ));
        };
        let nested = items
            .iter()
            .enumerate()
            .map(|(number, item)| primitive(item, &format!("{here}[{number}]")))
            .collect::<Result<Vec<_>, _>>()?;
        let judge: fn(usize, usize) -> bool = match kind.as_str() {
            "all_of" => |held, total| held == total,
            "any_of" => |held, _| held >= 1,
            "exactly_one" => |held, _| held == 1,
            _ => |held, _| held == 0,
        };
        return Ok(Box::new(move |record, board| {
            let mut held = 0;
            for each in &nested {
                held += usize::from(each(record, board)?);
            }
            Ok(judge(held, nested.len()))
        }));
    }
    if !KINDS.contains(&kind.as_str()) {
        return Err(format!(
            "{place}: {} is no primitive; known: {}",
            quoted(kind),
            named()
        ));
    }
    let Some(body) = body.as_object() else {
        return Err(format!("{here}: {kind} takes a table"));
    };
    let spec = Spec {
        body,
        place: &here,
        kind,
    };
    match kind.as_str() {
        "field" => field(&spec),
        "label" => label(&spec),
        "dependencies" => dependencies(&spec),
        "unique" => unique(&spec),
        "acyclic" => acyclic(&spec),
        "unchanged" | "no_more" | "retained" | "pull_proof" if body.contains_key("region") => {
            Ok(constant(false))
        }
        "unchanged" => unchanged(&spec),
        "no_more" => no_more(&spec),
        "names_ids" => names_ids(&spec),
        "retained" => retained(&spec),
        "no_implied_dependency" => no_implied_dependency(&spec),
        "no_added_dependency" => no_added_dependency(&spec),
        "pull_proof" => pull_proof(&spec),
        "matrix_profile" => matrix_profile(&spec),
        "readable" => Ok(readable::primitive(readable::parse(body, &here)?)),
        "archive_cited" => archive_cited(&spec),
        "qa_verdict" => Ok(constant(false)),
        "pulls_ready" => pulls_ready(&spec),
        "pulls_linked" => pulls_linked(&spec),
        "pulls_failing" => pulls_failing(&spec),
        "pulls_merged" => pulls_merged(&spec),
        "pulls_ended" => pulls_ended(&spec),
        "pulls_clear" => pulls_clear(&spec),
        "lens_verdict" => lens_verdict(&spec),
        _ => Ok(constant(true)), // pulls_changed: no board reads it any more
    }
}

fn constant(verdict: bool) -> Primitive {
    Box::new(move |_, _| Ok(verdict))
}

/// One primitive's parameters and where the policy declares them.
struct Spec<'a> {
    body: &'a Map<String, Value>,
    place: &'a str,
    kind: &'a str,
}

impl Spec<'_> {
    fn refused<T>(&self, why: impl std::fmt::Display) -> Result<T, String> {
        Err(format!("{}: {why}", self.place))
    }

    fn only(&self, known: &[&str]) -> Result<(), String> {
        let mut unknown: Vec<&str> = self
            .body
            .keys()
            .map(String::as_str)
            .filter(|key| !known.contains(key))
            .collect();
        unknown.sort_unstable();
        match unknown.as_slice() {
            [] => Ok(()),
            _ => self.refused(format!("{} has no key {}", self.kind, unknown.join(", "))),
        }
    }

    /// The parameter as a non-empty string.
    fn string(&self, key: &str) -> Option<String> {
        self.body
            .get(key)
            .and_then(Value::as_str)
            .filter(|value| !value.is_empty())
            .map(str::to_owned)
    }

    /// The pattern of `key`, none when the spec has no such parameter; `label` names it in the refusal.
    fn pattern(&self, key: &str, label: &str) -> Result<Option<Pattern>, String> {
        let Some(source) = self.body.get(key) else {
            return Ok(None);
        };
        let made = source
            .as_str()
            .ok_or_else(|| "expected a string".to_owned())
            .and_then(Pattern::new);
        match made {
            Ok(pattern) => Ok(Some(pattern)),
            Err(error) => self.refused(format!("{label} is not a regular expression: {error}")),
        }
    }

    fn states(&self, key: &str) -> Result<Vec<String>, String> {
        let spec = self.body.get(key).unwrap_or(&Value::Null);
        let names = match spec {
            Value::String(_) => std::slice::from_ref(spec),
            Value::Array(names) => names,
            _ => &[],
        };
        let states: Vec<String> = names
            .iter()
            .filter_map(Value::as_str)
            .map(strip)
            .filter(|name| !name.is_empty())
            .map(str::to_owned)
            .collect();
        if states.is_empty() || states.len() != names.len() {
            return Err(format!(
                "{}.{key}: expected a state name or a list of them",
                self.place
            ));
        }
        Ok(states)
    }
}

/// Python's `str.strip`, which also takes the four separators Unicode does not call white space.
pub(crate) fn strip(text: &str) -> &str {
    text.trim_matches(is_space)
}

pub(crate) fn is_space(letter: char) -> bool {
    letter.is_whitespace() || ('\x1c'..='\x1f').contains(&letter)
}

/// Python's `str` of a value.
fn text(value: &Value) -> String {
    match value {
        Value::String(text) => text.clone(),
        other => repr(other),
    }
}

/// Python's `==`, where `1`, `1.0` and `True` are one value.
fn same(left: &Value, right: &Value) -> bool {
    // as Python compares them: a bool or whole float is the integer it equals, held exactly
    let whole = |value: &Value| match value {
        Value::Bool(value) => Some(i128::from(*value)),
        other => other.as_number().and_then(Number::as_i128).or_else(|| {
            let float = other.as_f64().filter(|float| float.fract() == 0.0)?;
            format!("{float:.0}").parse().ok()
        }),
    };
    match (left, right) {
        (Value::Array(left), Value::Array(right)) => {
            left.len() == right.len() && left.iter().zip(right).all(|(l, r)| same(l, r))
        }
        (Value::Object(left), Value::Object(right)) => {
            left.len() == right.len()
                && left
                    .iter()
                    .all(|(key, value)| right.get(key).is_some_and(|other| same(value, other)))
        }
        _ => match (whole(left), whole(right)) {
            (None, None) => left == right,
            (left, right) => left == right,
        },
    }
}

/// The nonblank text of a scalar or list value.
fn texts(value: Option<&Value>) -> Vec<String> {
    let items = match value {
        None | Some(Value::Null) => &[],
        Some(Value::Array(items)) => items.as_slice(),
        Some(one) => std::slice::from_ref(one),
    };
    items
        .iter()
        .filter(|item| !item.is_null())
        .map(|item| strip(&text(item)).to_owned())
        .filter(|item| !item.is_empty())
        .collect()
}

impl Record<'_> {
    fn values(&self, name: &str) -> Vec<String> {
        texts(self.front.get(name))
    }

    /// `str(front.get(name) or "")`.
    fn held(&self, name: &str) -> String {
        self.front
            .get(name)
            .filter(|value| truthy(value))
            .map(text)
            .unwrap_or_default()
    }

    fn id(&self) -> String {
        strip(&self.held("id")).to_owned()
    }
}

fn keys(board: &dyn Board, names: &[String]) -> HashSet<String> {
    names.iter().map(|name| board.key_of(name)).collect()
}

fn field(spec: &Spec) -> Result<Primitive, String> {
    spec.only(&[
        "field",
        "matches",
        "in",
        "min",
        "not_matching",
        "except_self",
        "except_in",
    ])?;
    let Some(name) = spec.string("field") else {
        return spec.refused("field needs `field`, the front matter key it reads");
    };
    if spec.body.keys().all(|key| key == "field") {
        return spec.refused(format!(
            "field {name} needs `matches`, `in`, `min` or `not_matching`"
        ));
    }
    let clean = not_matching(spec, &name)?;
    let matches = spec.pattern("matches", &format!("field {name} `matches`"))?;
    let allowed: Option<HashSet<String>> = match spec.body.get("in") {
        Some(Value::Array(items)) => Some(items.iter().map(text).collect()),
        Some(_) => return spec.refused(format!("field {name} `in` must be a list")),
        None => None,
    };
    let only_clean = clean.is_some() && matches.is_none() && allowed.is_none();
    let minimum = match spec.body.get("min") {
        Some(value) => match value.as_u64() {
            Some(minimum) => minimum,
            None => return spec.refused(format!("field {name} `min` must be a whole number")),
        },
        None => u64::from(!only_clean),
    };
    Ok(Box::new(move |record, board| {
        let mut value = record.front.get(&name).cloned();
        // a rule on Start Criteria judges what a task waits on
        if let (true, Some(Value::Array(items))) = (name == "start_criteria", &mut value) {
            items.retain(|item| match item.as_object() {
                Some(item) => item
                    .get("kind")
                    .is_none_or(|kind| kind.as_str().is_some_and(|kind| WAITS.contains(&kind))),
                None => true,
            });
        }
        let values = texts(value.as_ref());
        let mut found = 0;
        for item in &values {
            let is_hit = match &matches {
                Some(pattern) => pattern.is_match(item)?,
                None => true,
            };
            found += u64::from(
                is_hit
                    && allowed
                        .as_ref()
                        .is_none_or(|allowed| allowed.contains(item)),
            );
        }
        Ok(found >= minimum
            && match &clean {
                Some(clean) => clean.holds(record, board, &values.join("\n"))?,
                None => true,
            })
    }))
}

/// The `not_matching` of a field: a text holds no match of it, but for a task in `except_in` states or the task's own
/// id with `except_self`.
struct Clean {
    unwanted: Pattern,
    except_self: bool,
    settled: Vec<String>,
}

impl Clean {
    fn holds(&self, record: &Record, board: &dyn Board, text: &str) -> Result<bool, String> {
        let own = record.id();
        let mut text = text.to_owned();
        // the search backtracks at every letter, so a text lacking the id's caseless tail ("-123") is not searched
        let tail = own.trim_start_matches(char::is_alphabetic);
        if self.except_self && !own.is_empty() && text.contains(tail) {
            let source = format!(r"(?i)(?<![\w-]){}(?![\w-])", fancy_regex::escape(&own));
            let mut kept = String::new();
            let mut from = 0;
            for found in Pattern::new(&source)?.found(&text)? {
                // each match is a slice of `text`, so where it starts is its distance from the first byte
                let at = found.as_ptr() as usize - text.as_ptr() as usize;
                kept.push_str(&text[from..at]);
                from = at + found.len();
            }
            kept.push_str(&text[from..]);
            text = kept;
        }
        if self.settled.is_empty() {
            return Ok(!self.unwanted.is_match(&text)?);
        }
        let settled = keys(board, &self.settled);
        Ok(self.unwanted.found(&text)?.iter().all(|found| {
            board
                .state_of(found)
                .is_some_and(|state| settled.contains(&state))
        }))
    }
}

fn not_matching(spec: &Spec, name: &str) -> Result<Option<Clean>, String> {
    let set = |key: &str| spec.body.get(key).is_some_and(truthy);
    for option in ["except_self", "except_in"] {
        if set(option) && !spec.body.contains_key("not_matching") {
            return spec.refused(format!("field `{option}` needs `not_matching`"));
        }
    }
    if !spec.body.contains_key("not_matching") {
        return Ok(None);
    }
    let settled = if spec.body.contains_key("except_in") {
        spec.states("except_in")?
    } else {
        Vec::new()
    };
    let unwanted = spec.pattern("not_matching", &format!("field {name} `not_matching`"))?;
    Ok(unwanted.map(|unwanted| Clean {
        unwanted,
        except_self: set("except_self"),
        settled,
    }))
}

fn label(spec: &Spec) -> Result<Primitive, String> {
    let keys: Vec<&str> = spec.body.keys().map(String::as_str).collect();
    if let (["contains"], Some(wanted)) = (keys.as_slice(), spec.string("contains")) {
        return Ok(Box::new(move |record, _| {
            Ok(record.values("labels").contains(&wanted))
        }));
    }
    if let (["prefix", "in"] | ["in", "prefix"], Some(prefix)) =
        (keys.as_slice(), spec.string("prefix"))
    {
        let Some(allowed) = spec.body["in"].as_array().filter(|items| !items.is_empty()) else {
            return spec
                .refused("label `in` must be a list of the values a prefixed label may take");
        };
        let allowed: HashSet<String> = allowed.iter().map(text).collect();
        return Ok(Box::new(move |record, _| {
            let labels = record.values("labels");
            let mut found = labels
                .iter()
                .filter_map(|label| label.strip_prefix(&prefix))
                .peekable();
            Ok(found.peek().is_some() && found.all(|value| allowed.contains(value)))
        }));
    }
    if let (["starts_with"], Some(start)) = (keys.as_slice(), spec.string("starts_with")) {
        return Ok(Box::new(move |record, _| {
            Ok(record
                .values("labels")
                .iter()
                .any(|label| label.starts_with(&start)))
        }));
    }
    spec.refused("label is `contains: <label>`, `starts_with: <text>`, or `prefix: <text>` with `in: [<values>]`")
}

fn dependencies(spec: &Spec) -> Result<Primitive, String> {
    spec.only(&["all_in"])?;
    let states = spec.states("all_in")?;
    Ok(Box::new(move |record, board| {
        let states = keys(board, &states);
        Ok(record.values("dependencies").iter().all(|task| {
            board.archived(task)
                || board
                    .state_of(task)
                    .is_some_and(|state| states.contains(&state))
        }))
    }))
}

fn unique(spec: &Spec) -> Result<Primitive, String> {
    spec.only(&["field"])?;
    let Some(name) = spec.string("field") else {
        return spec.refused(
            "unique needs `field`, the front matter key whose value no other open task may hold",
        );
    };
    Ok(Box::new(move |record, board| {
        let own = record.id().to_lowercase();
        Ok(!record.values(&name).iter().any(|value| {
            board
                .holders(&name, value)
                .iter()
                .any(|task| task.to_lowercase() != own)
        }))
    }))
}

fn lowered(values: &[String]) -> HashSet<String> {
    values.iter().map(|value| value.to_lowercase()).collect()
}

fn acyclic(spec: &Spec) -> Result<Primitive, String> {
    spec.only(&["field", "self_only"])?;
    let Some(name) = spec.string("field") else {
        return spec
            .refused("acyclic needs `field`, the front matter key whose values are task ids");
    };
    let self_only = spec.body.get("self_only").is_some_and(truthy);
    Ok(Box::new(move |record, board| {
        let own = record.id();
        let held = lowered(&record.values(&name));
        if held.contains(&own.to_lowercase()) || self_only {
            return Ok(!held.contains(&own.to_lowercase()));
        }
        let kept = record
            .earlier
            .map(|earlier| lowered(&earlier.values(&name)));
        if held.is_empty() || kept.is_some_and(|kept| !kept.is_empty() && held.is_subset(&kept)) {
            return Ok(true); // only an added value can close a loop; an older one is not this write's
        }
        let mut seen = HashSet::from([own.to_lowercase()]);
        let mut frontier = vec![own];
        while !frontier.is_empty() {
            frontier = frontier
                .iter()
                .flat_map(|value| board.holders(&name, value))
                .filter(|task| seen.insert(task.to_lowercase()))
                .collect();
        }
        Ok(held.is_disjoint(&seen))
    }))
}

/// The record's values of `name` that `kept` selects, each as often as it holds it, in one order.
fn selected(record: &Record, name: &str, kept: Option<&Pattern>) -> Result<Vec<String>, String> {
    let mut selected = Vec::new();
    for value in record.values(name) {
        if match kept {
            Some(pattern) => pattern.is_match(&value)?,
            None => true,
        } {
            selected.push(value);
        }
    }
    selected.sort_unstable();
    Ok(selected)
}

/// The `field` and optional `matches` of a primitive that compares a write to what it left.
fn compared(spec: &Spec, needs: &str) -> Result<(String, Option<Pattern>), String> {
    spec.only(&["field", "matches"])?;
    let Some(name) = spec.body.get("field").filter(|name| !name.is_null()) else {
        return spec.refused(format!(
            "{} needs `field`, the front matter key it {needs}",
            spec.kind
        ));
    };
    // `no_more` and `retained` read a null `matches` as none, where `unchanged` refuses it
    let none = spec.kind != "unchanged" && spec.body.get("matches").is_some_and(Value::is_null);
    let pattern = if none {
        None
    } else {
        spec.pattern("matches", &format!("{} `matches`", spec.kind))?
    };
    Ok((text(name), pattern))
}

fn unchanged(spec: &Spec) -> Result<Primitive, String> {
    let (name, kept) = compared(spec, "reads")?;
    Ok(Box::new(move |record, _| {
        let Some(earlier) = record.earlier else {
            return Ok(false);
        };
        Ok(match &kept {
            Some(kept) => {
                selected(record, &name, Some(kept))? == selected(earlier, &name, Some(kept))?
            }
            None => same(
                record.front.get(&name).unwrap_or(&Value::Null),
                earlier.front.get(&name).unwrap_or(&Value::Null),
            ),
        })
    }))
}

fn no_more(spec: &Spec) -> Result<Primitive, String> {
    let (name, found) = compared(spec, "counts")?;
    let count = move |record: &Record| -> Result<usize, String> {
        let values = record.values(&name);
        let Some(found) = &found else {
            return Ok(values.len());
        };
        values
            .iter()
            .try_fold(0, |count, value| Ok(count + found.found(value)?.len()))
    };
    Ok(Box::new(move |record, _| match record.earlier {
        Some(earlier) => Ok(count(record)? <= count(earlier)?),
        None => Ok(false),
    }))
}

fn retained(spec: &Spec) -> Result<Primitive, String> {
    let (name, found) = compared(spec, "reads")?;
    Ok(Box::new(move |record, _| {
        let Some(earlier) = record.earlier else {
            return Ok(true);
        };
        let mut left = selected(record, &name, found.as_ref())?
            .into_iter()
            .peekable();
        // both sorted: every earlier line must meet its own copy
        Ok(selected(earlier, &name, found.as_ref())?
            .iter()
            .all(|line| {
                while left.next_if(|held| held < line).is_some() {}
                left.next_if_eq(line).is_some()
            }))
    }))
}

fn names_ids(spec: &Spec) -> Result<Primitive, String> {
    let ids = NamesIds::read(spec)?;
    Ok(Box::new(move |record, _| {
        Ok(ids.missing(record)?.is_empty())
    }))
}

struct NamesIds {
    source: String,
    listed: Pattern,
    target: String,
    named: Pattern,
}

impl NamesIds {
    fn read(spec: &Spec) -> Result<Self, String> {
        spec.only(&["from", "matches", "in", "named"])?;
        let Some(pattern) = spec.string("matches") else {
            return spec.refused("names_ids needs `matches`, the pattern that finds an ID");
        };
        let (Some(source), Some(target)) = (spec.string("from"), spec.string("in")) else {
            return spec.refused(
                "names_ids needs `from` and `in`, the front matter keys that list and name the IDs",
            );
        };
        let named = spec
            .body
            .get("named")
            .map_or(Some(pattern.as_str()), Value::as_str);
        let both = Pattern::new(&pattern)
            .and_then(|listed| Ok((listed, Pattern::new(named.ok_or("expected a string")?)?)));
        match both {
            Ok((listed, named)) => Ok(Self {
                source,
                listed,
                target,
                named,
            }),
            Err(error) => spec.refused(format!(
                "names_ids `matches` or `named` is not a regular expression: {error}"
            )),
        }
    }

    /// The listed IDs the record leaves unnamed, each once, in the order first listed.
    fn missing(&self, record: &Record) -> Result<Vec<String>, String> {
        let mut named = HashSet::new();
        for value in record.values(&self.target) {
            named.extend(self.named.found(&value)?.iter().map(|id| id.to_lowercase()));
        }
        let mut missing: Vec<(String, String)> = Vec::new();
        for value in record.values(&self.source) {
            for id in self.listed.found(&value)? {
                let key = id.to_lowercase();
                if named.contains(&key) {
                    continue;
                }
                match missing.iter_mut().find(|(held, _)| *held == key) {
                    Some(held) => id.clone_into(&mut held.1),
                    None => missing.push((key, id.to_owned())),
                }
            }
        }
        Ok(missing.into_iter().map(|(_, id)| id).collect())
    }
}

/// What a rule's refusal adds to its reason: what a `readable` or `names_ids` requirement found broken.
pub(crate) type Explain = Box<dyn Fn(&Record) -> Result<String, String> + Send + Sync>;

pub(crate) fn explainer(require: &Value, place: &str) -> Result<Option<Explain>, String> {
    let one = require.as_object().filter(|table| table.len() == 1);
    let Some((kind, Value::Object(body))) = one.and_then(|table| table.iter().next()) else {
        return Ok(None);
    };
    let here = format!("{place}.{kind}");
    Ok(match kind.as_str() {
        "readable" => {
            let template = readable::parse(body, &here)?;
            Some(Box::new(move |record| {
                Ok(readable::broken(&template, record.body))
            }))
        }
        "names_ids" => {
            let ids = NamesIds::read(&Spec {
                body,
                place: &here,
                kind,
            })?;
            Some(Box::new(move |record| {
                let missing = ids.missing(record)?;
                let verb = if missing.len() == 1 { "is" } else { "are" };
                Ok(if missing.is_empty() {
                    String::new()
                } else {
                    format!("{} {verb} not named", missing.join(", "))
                })
            }))
        }
        _ => None,
    })
}

/// The task id a `dependencies` value names: `TASK-5#2` depends on `TASK-5`.
fn node(value: &str) -> String {
    strip(value.split('#').next().unwrap_or_default()).to_lowercase()
}

fn nodes(values: &[String]) -> Vec<String> {
    values.iter().map(|value| node(value)).collect()
}

/// The `held` dependencies this write adds; an older edge is not its to judge.
fn added(record: &Record, held: &[String]) -> HashSet<String> {
    let kept: HashSet<String> = record
        .earlier
        .map(|earlier| nodes(&earlier.values("dependencies")).into_iter().collect())
        .unwrap_or_default();
    held.iter()
        .filter(|task| !kept.contains(*task))
        .cloned()
        .collect()
}

/// Whether `goal` is a dependency of any of `starts`, reading only the tasks the walk reaches, a level at a time.
fn reaches(board: &dyn Board, starts: Vec<String>, goal: &str) -> bool {
    let mut seen: HashSet<String> = starts.iter().cloned().collect();
    let mut frontier = starts;
    while !frontier.is_empty() && !seen.contains(goal) {
        let found = board.dependencies_of(&frontier);
        frontier = found
            .values()
            .flatten()
            .map(|value| node(value))
            .filter(|task| !seen.contains(task))
            .collect::<HashSet<_>>()
            .into_iter()
            .collect();
        seen.extend(frontier.iter().cloned());
    }
    seen.contains(goal)
}

fn no_implied_dependency(spec: &Spec) -> Result<Primitive, String> {
    spec.only(&[])?;
    Ok(Box::new(move |record, board| {
        let held = nodes(&record.values("dependencies"));
        Ok(!added(record, &held).iter().any(|target| {
            let others = held.iter().filter(|via| *via != target).cloned().collect();
            reaches(board, others, target)
        }))
    }))
}

fn no_added_dependency(spec: &Spec) -> Result<Primitive, String> {
    spec.only(&["labelled"])?;
    let Some(label) = spec.string("labelled") else {
        return spec.refused(
            "no_added_dependency needs `labelled`, the label no added dependency may carry",
        );
    };
    // a label that names a field, as `kind-decide` does, is held by that field
    let (name, value) = LABELLED
        .iter()
        .find_map(|(field, allowed)| {
            let value = label.strip_prefix(field)?.strip_prefix('-')?;
            allowed
                .contains(&value)
                .then(|| ((*field).to_owned(), value.to_owned()))
        })
        .unwrap_or_else(|| ("labels".to_owned(), label.clone()));
    Ok(Box::new(move |record, board| {
        let added = added(record, &nodes(&record.values("dependencies")));
        Ok(added.is_empty()
            || board
                .holders(&name, &value)
                .iter()
                .all(|task| !added.contains(&task.to_lowercase())))
    }))
}

/// The task's links of one of `roles`, as `(repository, number)`.
fn linked(record: &Record, board: &dyn Board, roles: &[&str]) -> Vec<(String, i64)> {
    board
        .linked(&record.held("uuid"))
        .into_iter()
        .filter(|(role, _, _)| roles.contains(&role.as_str()))
        .map(|(_, repo, number)| (repo, number))
        .collect()
}

const ROLES: &[&str] = &["delivers", "cites"];

/// The verdict record of each pull request the task links, none for one the store does not hold.
fn pulls(record: &Record, board: &dyn Board, roles: &[&str]) -> Vec<Option<Value>> {
    linked(record, board, roles)
        .iter()
        .map(|(repo, number)| board.pull_of(repo, *number))
        .collect()
}

/// The pull requests a gate judges: the closed ones are skipped while another is not closed.
fn counted(mut pulls: Vec<Option<Value>>) -> Vec<Option<Value>> {
    let open = |pull: &Option<Value>| pull.as_ref().is_none_or(|pull| pull["state"] != "closed");
    if pulls.iter().any(open) {
        pulls.retain(open);
    }
    pulls
}

fn pull_proof(spec: &Spec) -> Result<Primitive, String> {
    spec.only(&["field", "matches"])?;
    let Some(name) = spec
        .body
        .get("field")
        .filter(|name| !name.is_null())
        .map(text)
    else {
        return spec
            .refused("pull_proof needs `field`, the front matter key whose lines hold the proof");
    };
    let Some(selects) = spec.pattern("matches", "pull_proof `matches`")? else {
        return spec.refused("pull_proof needs `matches`, the pattern that selects a proof line");
    };
    Ok(Box::new(move |record, board| {
        let links = linked(record, board, ROLES);
        let mut proof = Vec::new();
        // Python's `str.splitlines`; the empty line a `\r\n` leaves here names nothing
        let text = record.values(&name).join("\n");
        for line in text.split(|letter| {
            matches!(
                letter,
                '\n' | '\r' | '\x0b' | '\x0c' | '\x1c'
                    ..='\x1e' | '\u{85}' | '\u{2028}' | '\u{2029}'
            )
        }) {
            if !line.is_empty() && selects.is_match(line)? {
                proof.push(line);
            }
        }
        for (repo, number) in &links {
            let (owner, short) = repo.split_once('/').unwrap_or((repo, ""));
            let mut spelled = vec![
                format!(
                    r"(?i)github\.com/{}/pull/{number}(?!\d)",
                    fancy_regex::escape(repo)
                ),
                format!(
                    r"(?i)(?<![\w/#-])(?:{}/)?{}#{number}(?!\d)",
                    fancy_regex::escape(owner),
                    fancy_regex::escape(short)
                ),
            ];
            // a bare number names the one pull request that holds it
            if links
                .iter()
                .all(|(other, held)| held != number || other == repo)
            {
                spelled.push(format!(r"(?i)(?<![\w/#-])#{number}(?!\d)"));
            }
            let spelled = spelled
                .iter()
                .map(|source| Pattern::new(source))
                .collect::<Result<Vec<_>, _>>()?;
            let mut named = false;
            for line in &proof {
                for pattern in &spelled {
                    named = named || pattern.is_match(line)?;
                }
            }
            if !named {
                return Ok(false);
            }
        }
        Ok(true)
    }))
}

fn matrix_profile(spec: &Spec) -> Result<Primitive, String> {
    spec.only(&[])?;
    Ok(Box::new(move |record, board| {
        let named = |name: &str| {
            record
                .front
                .get(name)
                .filter(|value| truthy(value))
                .map(text)
        };
        let (Some(kind), Some(size)) = (named("kind"), named("size")) else {
            return Ok(true);
        };
        let cell = &board.matrix()[&kind][&size];
        if !truthy(cell) {
            return Ok(true);
        }
        let approved = cell["model"] == "standard"
            && record
                .front
                .get("acceptance_criteria")
                .and_then(Value::as_array)
                .is_some_and(|criteria| {
                    criteria.iter().any(|line| {
                        strip(&text(line))
                            .to_lowercase()
                            .starts_with(RENDER_APPROVAL)
                    })
                });
        let lifted = serde_json::json!({ "model": "deep", "effort": "high" });
        let cell = if approved { &lifted } else { cell };
        Ok(["model", "effort"].iter().all(|part| {
            same(
                record.front.get(*part).unwrap_or(&Value::Null),
                &cell[*part],
            )
        }))
    }))
}

fn archive_cited(spec: &Spec) -> Result<Primitive, String> {
    // `superseded` and `obsolete` are accepted and ignored: a stored row still carries them until its migration runs
    spec.only(&["prefixes", "exempt", "superseded", "obsolete"])?;
    let missing: Vec<&str> = ["prefixes", "exempt"]
        .into_iter()
        .filter(|key| !spec.body.get(*key).is_some_and(truthy))
        .collect();
    if !missing.is_empty() {
        return spec.refused(format!("archive_cited needs {}", missing.join(", ")));
    }
    // as declared: a prefix that ends in a space asks for one
    let declared = |key: &str| {
        spec.body[key]
            .as_array()
            .and_then(|items| {
                items
                    .iter()
                    .map(|item| item.as_str().map(str::to_owned))
                    .collect()
            })
            .map_or_else(
                || spec.refused(format!("archive_cited `{key}` is a list of text")),
                Ok::<Vec<String>, String>,
            )
    };
    let prefixes = declared("prefixes")?;
    let exempt = lowered(&declared("exempt")?);
    Ok(Box::new(move |record, board| {
        let latest = record.values("comments").pop().unwrap_or_default();
        let Some(asked) = prefixes
            .iter()
            .find_map(|prefix| latest.strip_prefix(prefix.as_str()))
        else {
            return Ok(true);
        };
        if exempt.contains(&board.key_of(&record.held("status")).to_lowercase()) {
            return Ok(true);
        }
        let states: Vec<Value> = pulls(record, board, ROLES)
            .into_iter()
            .flatten()
            .map(|pull| pull["state"].clone())
            .collect();
        Ok(states.iter().all(|state| state == "closed")
            || (states.iter().all(|state| state != "merged") && !strip(asked).is_empty()))
    }))
}

fn pulls_ready(spec: &Spec) -> Result<Primitive, String> {
    spec.only(&["added"])?;
    let added = match spec.body.get("added") {
        None => false,
        Some(Value::Bool(added)) => *added,
        Some(_) => return spec.refused("pulls_ready `added` is true or false"),
    };
    let page = Pattern::new(r"github\.com/[^/\s]+/[^/\s]+/pull/\d+")?;
    let cited = move |record: &Record| -> Result<Vec<(String, i64)>, String> {
        let text = record.values("references").join("\n");
        let mut cited: Vec<(String, i64)> = Vec::new();
        for found in page.found(&text)? {
            let parts: Vec<&str> = found.split('/').collect();
            if let [_, owner, name, _, number] = parts[..]
                && let Ok(number) = number.parse()
            {
                let pull = (format!("{owner}/{name}"), number);
                if !cited.contains(&pull) {
                    cited.push(pull);
                }
            }
        }
        Ok(cited)
    };
    Ok(Box::new(move |record, board| {
        let judged = if added {
            let kept = record.earlier.map(&cited).transpose()?.unwrap_or_default();
            cited(record)?
                .iter()
                .filter(|pull| !kept.contains(pull))
                .map(|(repo, number)| board.pull_of(repo, *number))
                .collect()
        } else {
            pulls(record, board, ROLES)
        };
        Ok(counted(judged).iter().all(|pull| {
            pull.as_ref().is_some_and(|pull| {
                pull["state"] == "merged"
                    || (pull["state"] == "open"
                        && !truthy(&pull["draft"])
                        && pull["checks"] == "passed")
            })
        }))
    }))
}

fn pulls_linked(spec: &Spec) -> Result<Primitive, String> {
    spec.only(&[])?;
    Ok(Box::new(move |record, board| {
        Ok(!linked(record, board, &["delivers"]).is_empty())
    }))
}

fn pulls_failing(spec: &Spec) -> Result<Primitive, String> {
    spec.only(&[])?;
    Ok(Box::new(move |record, board| {
        Ok(pulls(record, board, ROLES)
            .iter()
            .flatten()
            .any(|pull| pull["state"] == "open" && pull["checks"] == "failed"))
    }))
}

fn pulls_merged(spec: &Spec) -> Result<Primitive, String> {
    spec.only(&[])?;
    // a cited pull request is another task's delivery
    Ok(Box::new(move |record, board| {
        Ok(pulls(record, board, &["delivers"])
            .iter()
            .flatten()
            .any(|pull| pull["state"] == "merged"))
    }))
}

fn pulls_ended(spec: &Spec) -> Result<Primitive, String> {
    spec.only(&[])?;
    Ok(Box::new(move |record, board| {
        Ok(pulls(record, board, &["delivers"]).iter().all(|pull| {
            pull.as_ref()
                .is_some_and(|pull| pull["state"] == "merged" || pull["state"] == "closed")
        }))
    }))
}

fn pulls_clear(spec: &Spec) -> Result<Primitive, String> {
    spec.only(&[])?;
    Ok(Box::new(move |record, board| {
        Ok(counted(pulls(record, board, ROLES)).iter().all(|pull| {
            pull.as_ref().is_some_and(|pull| {
                pull["state"] == "merged"
                    || (!truthy(&pull["threads"])
                        && pull["conflict"] != "conflicted"
                        && pull["conflict"] != "unknown")
            })
        }))
    }))
}

fn lens_verdict(spec: &Spec) -> Result<Primitive, String> {
    spec.only(&[
        "machine", "state", "started", "passed", "repassed", "matches",
    ])?;
    let needed = |key: &str| match spec.string(key) {
        Some(value) => Ok(value),
        None => spec.refused(format!("lens_verdict needs `{key}`, a non-empty string")),
    };
    let (machine, state) = (needed("machine")?, needed("state")?);
    let (started, passed) = (needed("started")?, needed("passed")?);
    needed("matches")?;
    let repassed = spec
        .body
        .contains_key("repassed")
        .then(|| needed("repassed"))
        .transpose()?;
    let Some(wanted) = spec.pattern("matches", "lens_verdict `matches`")? else {
        return spec.refused("lens_verdict needs `matches`, a non-empty string");
    };
    Ok(Box::new(move |record, board| {
        for criterion in record.values("checked_criteria") {
            if wanted.is_match(&criterion)? {
                return Ok(true);
            }
        }
        let trail = board.trail_of(&machine, &record.held("id"));
        let Some(launched) = trail
            .iter()
            .rposition(|step| step["event"] == started.as_str())
        else {
            return Ok(true);
        };
        let last = (1..trail.len()).rev().find(|&at| {
            let (before, event) = (&trail[at - 1], &trail[at]["event"]);
            repassed
                .as_deref()
                .is_some_and(|repassed| event == repassed)
                || (event == passed.as_str()
                    && before["state"]
                        .as_str()
                        .is_some_and(|held| held.strip_suffix("_dirty").unwrap_or(held) == state))
        });
        Ok(last.is_some_and(|last| last > launched))
    }))
}
