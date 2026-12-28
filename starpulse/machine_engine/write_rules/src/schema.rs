//! The part of JSON Schema that `machine.schema.json` uses, judged as Python's `jsonschema` judges it: the same errors in
//! the same order, and `best_match`'s choice of the one to report, so both name the same value of a file.

use std::cmp::Reverse;
use std::collections::HashMap;
use std::sync::{LazyLock, Mutex, PoisonError};

use fancy_regex::Regex;
use serde_json::Value;

use crate::yaml::{Kind, Node};
use starpulse_contracts::{quoted, repr};

/// A key or an index on the way from the document to a value in it.
#[derive(Clone, Debug, PartialEq, Eq, PartialOrd, Ord)]
pub(crate) enum Step {
    Key(String),
    Index(usize),
}

#[derive(Debug)]
pub(crate) struct Fault {
    pub path: Vec<Step>,
    pub message: String,
    keyword: String,
    matches_type: bool,
    /// Under `oneOf`, what each alternative refused, with paths from this value.
    context: Vec<Fault>,
}

type Relevance<'a> = (Reverse<usize>, &'a [Step], bool, bool);

fn relevance(fault: &Fault) -> Relevance<'_> {
    (
        Reverse(fault.path.len()),
        &fault.path,
        fault.keyword != "oneOf",
        !fault.matches_type,
    )
}

fn is_type(instance: &Node, name: &str) -> bool {
    match (name, &instance.kind) {
        ("null", Kind::Null)
        | ("boolean", Kind::Bool(_))
        | ("string", Kind::Str(_))
        | ("array", Kind::Seq(_))
        | ("object", Kind::Map(_))
        | ("number", Kind::Int(_) | Kind::Float(_))
        | ("integer", Kind::Int(_)) => true,
        ("integer", Kind::Float(number)) => number.fract() == 0.0,
        _ => false,
    }
}

/// Equal as JSON Schema compares: a number is never a boolean.
#[expect(
    clippy::float_cmp,
    clippy::cast_precision_loss,
    reason = "Python compares the numbers exactly"
)]
fn equal(one: &Node, other: &Node) -> bool {
    match (&one.kind, &other.kind) {
        (Kind::Int(a), Kind::Float(b)) | (Kind::Float(b), Kind::Int(a)) => *a as f64 == *b,
        _ => one.to_json() == other.to_json(),
    }
}

fn has_type(schema: &Value, instance: &Node) -> bool {
    match &schema["type"] {
        Value::String(name) => is_type(instance, name),
        Value::Array(names) => names
            .iter()
            .filter_map(Value::as_str)
            .any(|name| is_type(instance, name)),
        _ => false,
    }
}

fn number(value: &Value) -> usize {
    usize::try_from(value.as_u64().unwrap_or_default()).unwrap_or(usize::MAX)
}

/// The schema's `pattern`, compiled once.
fn compiled(pattern: &str) -> Regex {
    static COMPILED: LazyLock<Mutex<HashMap<String, Regex>>> = LazyLock::new(Mutex::default);
    let mut kept = COMPILED.lock().unwrap_or_else(PoisonError::into_inner);
    let compile = || {
        // Python's `$` also matches before a last newline
        let spelled = match pattern.strip_suffix('$') {
            Some(open) => format!("{open}(?=\\n?\\z)"),
            None => pattern.to_owned(),
        };
        Regex::new(&spelled).expect("the schema's own pattern")
    };
    kept.entry(pattern.to_owned())
        .or_insert_with(compile)
        .clone()
}

struct Judge<'s> {
    root: &'s Value,
    faults: Vec<Fault>,
}

impl<'s> Judge<'s> {
    fn refuse(
        &mut self,
        schema: &Value,
        keyword: &str,
        instance: &Node,
        path: &[Step],
        message: String,
    ) {
        self.faults.push(Fault {
            path: path.to_vec(),
            message,
            keyword: keyword.to_owned(),
            matches_type: has_type(schema, instance),
            context: Vec::new(),
        });
    }

    fn faults_of(&self, schema: &'s Value, instance: &Node) -> Vec<Fault> {
        let mut judge = Judge {
            root: self.root,
            faults: Vec::new(),
        };
        judge.judge(schema, instance, &mut Vec::new());
        judge.faults
    }

    fn descend(&mut self, schema: &'s Value, instance: &Node, path: &mut Vec<Step>, step: Step) {
        path.push(step);
        self.judge(schema, instance, path);
        path.pop();
    }

    fn judge(&mut self, schema: &'s Value, instance: &Node, path: &mut Vec<Step>) {
        let Value::Object(keywords) = schema else {
            return;
        };
        for (keyword, rule) in keywords {
            match keyword.as_str() {
                "$ref" => {
                    let target = rule.as_str().and_then(|name| name.strip_prefix('#'));
                    let target = target.and_then(|pointer| self.root.pointer(pointer));
                    self.judge(target.expect("the schema's own reference"), instance, path);
                }
                "items" => {
                    for (at, item) in instance.items().iter().enumerate() {
                        self.descend(rule, item, path, Step::Index(at));
                    }
                }
                "required" => self.required(schema, rule, instance, path),
                "properties" => {
                    for (name, rule) in rule.as_object().expect("properties are named") {
                        if let Some(value) = instance.get(name) {
                            self.descend(rule, value, path, Step::Key(name.clone()));
                        }
                    }
                }
                "additionalProperties" => self.additional(schema, rule, instance, path),
                "propertyNames" => {
                    for (key, _) in instance.entries() {
                        self.judge(rule, key, path);
                    }
                }
                "oneOf" => self.one_of(schema, rule, instance, path),
                "title" | "description" | "$schema" | "$defs" | "default" => {}
                keyword => {
                    if let Some(message) = self.failed(keyword, schema, rule, instance) {
                        self.refuse(schema, keyword, instance, path, message);
                    }
                }
            }
        }
    }

    /// What `instance` breaks of a keyword that judges the value itself, in the words to report.
    #[expect(
        clippy::cast_precision_loss,
        reason = "Python compares the numbers exactly"
    )]
    fn failed(
        &self,
        keyword: &str,
        schema: &Value,
        rule: &'s Value,
        instance: &Node,
    ) -> Option<String> {
        let shown = instance.to_json();
        let text = instance.as_str();
        let items = instance.items();
        let properties = instance.entries().len();
        let (broken, words) = match keyword {
            "type" => (!has_type(schema, instance), {
                let types = rule
                    .as_array()
                    .map_or(std::slice::from_ref(rule), Vec::as_slice);
                format!("is not of type {}", each(types))
            }),
            "enum" => {
                let among = rule.as_array().expect("enum lists values");
                (
                    text.is_none() || !among.contains(&shown),
                    format!("is not one of {}", repr(rule)),
                )
            }
            "pattern" => {
                let pattern = rule.as_str().expect("a pattern is text");
                let missed =
                    text.is_some_and(|text| !compiled(pattern).is_match(text).unwrap_or(false));
                (missed, format!("does not match {}", quoted(pattern)))
            }
            "minLength" => {
                let short = text.is_some_and(|text| text.chars().count() < number(rule));
                (short, shortfall(rule, "is too short"))
            }
            "minimum" => {
                let least = rule.as_f64().expect("a minimum is a number");
                let below = match instance.kind {
                    Kind::Int(value) => (value as f64) < least,
                    Kind::Float(value) => value < least,
                    _ => false,
                };
                (below, format!("is less than the minimum of {}", repr(rule)))
            }
            "minItems" => {
                let short = is_type(instance, "array") && items.len() < number(rule);
                (short, shortfall(rule, "is too short"))
            }
            "uniqueItems" => {
                let mut earlier = items.iter().enumerate();
                let repeated =
                    earlier.any(|(at, item)| items[..at].iter().any(|other| equal(other, item)));
                (
                    rule == &Value::Bool(true) && repeated,
                    "has non-unique elements".to_owned(),
                )
            }
            "minProperties" => {
                let few = is_type(instance, "object") && properties < number(rule);
                (few, shortfall(rule, "does not have enough properties"))
            }
            "maxProperties" => (
                properties > number(rule),
                if number(rule) == 0 {
                    "is expected to be empty".to_owned()
                } else {
                    "has too many properties".to_owned()
                },
            ),
            "not" => (
                self.faults_of(rule, instance).is_empty(),
                format!("should not be valid under {}", repr(rule)),
            ),
            unknown => {
                panic!("machine.schema.json uses {unknown}, which the crate does not judge")
            }
        };
        broken.then(|| format!("{} {words}", repr(&shown)))
    }

    fn required(&mut self, schema: &Value, rule: &Value, instance: &Node, path: &[Step]) {
        if !is_type(instance, "object") {
            return;
        }
        let names = rule.as_array().expect("required lists names");
        for name in names.iter().filter_map(Value::as_str) {
            if instance.get(name).is_none() {
                let message = format!("{} is a required property", quoted(name));
                self.refuse(schema, "required", instance, path, message);
            }
        }
    }

    /// The keys `properties` does not name: refused together when `rule` is false, else each judged by it.
    fn additional(
        &mut self,
        schema: &'s Value,
        rule: &'s Value,
        instance: &Node,
        path: &mut Vec<Step>,
    ) {
        let declared = schema["properties"].as_object();
        let known = |key: &Node| {
            let both = declared.zip(key.as_str());
            both.is_some_and(|(names, name)| names.contains_key(name))
        };
        let extra: Vec<&(Node, Node)> = instance
            .entries()
            .iter()
            .filter(|(key, _)| !known(key))
            .collect();
        if rule != &Value::Bool(false) {
            for (key, value) in extra {
                let name = key
                    .as_str()
                    .map_or_else(|| key.to_json().to_string(), str::to_owned);
                self.descend(rule, value, path, Step::Key(name));
            }
        } else if !extra.is_empty() {
            let mut names: Vec<Value> = extra.iter().map(|(key, _)| key.to_json()).collect();
            names.sort_by_key(|name| name.as_str().map_or_else(|| repr(name), str::to_owned));
            let verb = if names.len() == 1 { "was" } else { "were" };
            let message = format!(
                "Additional properties are not allowed ({} {verb} unexpected)",
                each(&names)
            );
            self.refuse(schema, "additionalProperties", instance, path, message);
        }
    }

    fn one_of(&mut self, schema: &Value, rule: &'s Value, instance: &Node, path: &[Step]) {
        let mut context = Vec::new();
        let mut valid = Vec::new();
        for alternative in rule.as_array().expect("oneOf lists schemas") {
            let faults = self.faults_of(alternative, instance);
            if faults.is_empty() {
                valid.push(alternative);
            }
            context.extend(faults);
        }
        if valid.len() == 1 {
            return;
        }
        let shown = repr(&instance.to_json());
        let message = if valid.is_empty() {
            format!("{shown} is not valid under any of the given schemas")
        } else {
            // as `jsonschema` lists them: the first that took it goes last
            valid.rotate_left(1);
            let each: Vec<String> = valid.iter().map(|schema| repr(schema)).collect();
            format!("{shown} is valid under each of {}", each.join(", "))
        };
        self.refuse(schema, "oneOf", instance, path, message);
        if let Some(refused) = self.faults.last_mut().filter(|_| valid.is_empty()) {
            refused.context = context;
        }
    }
}

/// Each value as Python writes it, comma separated.
fn each(values: &[Value]) -> String {
    let written: Vec<String> = values.iter().map(repr).collect();
    written.join(", ")
}

/// The words for a value holding fewer than `rule` asks, which `jsonschema` words apart when it asks for one.
fn shortfall(rule: &Value, words: &str) -> String {
    let words = if number(rule) == 1 {
        "should be non-empty"
    } else {
        words
    };
    words.to_owned()
}

/// The fault of `instance` to report, the one `jsonschema.exceptions.best_match` picks.
pub(crate) fn refusal(schema: &Value, instance: &Node) -> Option<Fault> {
    let judge = Judge {
        root: schema,
        faults: Vec::new(),
    };
    // Python takes the first of equally relevant faults
    let mut best = judge
        .faults_of(schema, instance)
        .into_iter()
        .reduce(|best, next| {
            if relevance(&next) > relevance(&best) {
                next
            } else {
                best
            }
        })?;
    while !best.context.is_empty() {
        let mut order: Vec<usize> = (0..best.context.len()).collect();
        order.sort_by(|&a, &b| relevance(&best.context[a]).cmp(&relevance(&best.context[b])));
        if order.len() > 1
            && relevance(&best.context[order[0]]) == relevance(&best.context[order[1]])
        {
            break;
        }
        let mut deeper = best.context.swap_remove(order[0]);
        deeper.path.splice(0..0, best.path);
        best = deeper;
    }
    Some(best)
}
