//! The one condition language: fixed blocks over the stored fields of each subject's records, compiled once, with an
//! index from each field to the conditions that read it.

use std::borrow::Cow;
use std::collections::{BTreeSet, HashMap};

use fancy_regex::Regex;
use serde_json::{Map, Number, Value};
use starpulse_contracts::repr;

use crate::pattern::Pattern;
use crate::runner::equal;
use crate::spelling::{fixed, form, formed};

/// A field of a subject, as `(subject, field)`.
pub type Field = (String, String);

/// The subject holding the task as it was before a write, which the comparing operators read.
const BEFORE: &str = "task_before";

/// Where a condition reads its subjects' records.
pub trait Subjects {
    /// The value of `field` in each record of `subject`, null where a record lacks it; lent where a record holds it, for
    /// a comment list is long and every clause on it reads it.
    ///
    /// # Errors
    ///
    /// Why the records could not be read.
    fn values(&self, subject: &str, field: &str) -> Result<Vec<Cow<'_, Value>>, String>;
}

/// Each subject's records as a list under its name.
impl Subjects for Map<String, Value> {
    fn values(&self, subject: &str, field: &str) -> Result<Vec<Cow<'_, Value>>, String> {
        let records = self.get(subject).and_then(Value::as_array);
        let held = records.into_iter().flatten();
        Ok(held
            .map(|record| record.get(field).map_or_else(Cow::default, Cow::Borrowed))
            .collect())
    }
}

/// Python's `str.strip`, which also takes the four separators Unicode does not call white space.
#[must_use]
pub fn strip(text: &str) -> &str {
    text.trim_matches(|letter: char| letter.is_whitespace() || ('\x1c'..='\x1f').contains(&letter))
}

/// Python's `str` of a value.
#[must_use]
pub fn text(value: &Value) -> String {
    match value {
        Value::String(text) => text.clone(),
        other => repr(other),
    }
}

/// The nonblank text of a scalar or list value.
#[must_use]
pub fn texts(value: &Value) -> Vec<String> {
    let items = match value {
        Value::Null => &[],
        Value::Array(items) => items.as_slice(),
        one => std::slice::from_ref(one),
    };
    items
        .iter()
        .filter(|item| !item.is_null())
        .map(|item| strip(&text(item)).to_owned())
        .filter(|item| !item.is_empty())
        .collect()
}

#[must_use]
/// Python's `==`, where `1`, `1.0` and `True` are one value.
pub fn same(left: &Value, right: &Value) -> bool {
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

/// One block: a group of blocks, or a test of one field.
#[derive(Debug)]
pub(crate) enum Block {
    All(Vec<Block>),
    Any(Vec<Block>),
    No(Vec<Block>),
    Test(Field, Test),
}

#[derive(Debug)]
pub(crate) enum Test {
    Is(Value),
    IsNot(Value),
    In(Value),
    Has(Value),
    AllMatch(Regex),
    Set,
    Unset,
    Matches(Pattern),
    NoMatch(Pattern),
    AtLeast(u64, Option<Pattern>),
    Unchanged,
    NoMore(Option<Pattern>),
    Retained,
    LastAfter {
        last: Vec<(String, Vec<String>)>,
        after: String,
    },
    /// A whole-value comparison of a fixed-value field, its value in the shared form, with that value as written.
    Spelled(Box<Test>, Value),
}

/// The finds of `pattern` in the texts of `value`, or the number of texts without one.
fn counted(value: &Value, pattern: Option<&Pattern>) -> Result<usize, String> {
    let held = texts(value);
    let Some(pattern) = pattern else {
        return Ok(held.len());
    };
    held.iter()
        .try_fold(0, |count, text| Ok(count + pattern.found(text)?.len()))
}

/// How many texts of `value` find `pattern`.
fn hits(value: &Value, pattern: Option<&Pattern>) -> Result<u64, String> {
    let mut hits = 0;
    for text in texts(value) {
        hits += u64::from(match pattern {
            Some(pattern) => pattern.is_match(&text)?,
            None => true,
        });
    }
    Ok(hits)
}

impl Test {
    /// Whether the value `held` passes; a field its record lacks is held as null.
    pub(crate) fn passes(&self, held: &Value) -> Result<bool, String> {
        let among = |list: &Value, wanted: &Value| {
            list.as_array()
                .is_some_and(|items| items.iter().any(|item| equal(item, wanted)))
        };
        let set = || match held {
            Value::Null => false,
            Value::String(text) => !text.is_empty(),
            Value::Array(items) => !items.is_empty(),
            Value::Object(fields) => !fields.is_empty(),
            _ => true,
        };
        Ok(match self {
            Self::Is(value) => equal(held, value),
            Self::IsNot(value) => !equal(held, value),
            Self::In(values) => among(values, held),
            Self::Has(value) => among(held, value),
            Self::AllMatch(pattern) => {
                let items = held.as_array().map_or(&[][..], Vec::as_slice);
                for item in items {
                    let Some(text) = item.as_str() else {
                        return Ok(false);
                    };
                    if !pattern.is_match(text).map_err(|error| error.to_string())? {
                        return Ok(false);
                    }
                }
                !items.is_empty()
            }
            Self::Set => set(),
            Self::Unset => !set(),
            Self::Matches(pattern) => hits(held, Some(pattern))? > 0,
            Self::NoMatch(pattern) => hits(held, Some(pattern))? == 0,
            Self::AtLeast(least, pattern) => hits(held, pattern.as_ref())? >= *least,
            Self::LastAfter { last, after } => last_after(held, last, after),
            Self::Spelled(test, _) => test.passes(&formed(held))?,
            Self::Unchanged | Self::NoMore(_) | Self::Retained => {
                return Err("this test compares a write with the record it replaces".to_owned());
            }
        })
    }

    /// The comparison the test makes, in whichever spelling.
    pub(crate) fn comparison(&self) -> &Self {
        match self {
            Self::Spelled(test, _) => test,
            test => test,
        }
    }

    /// Whether the test reads the record a write replaces.
    pub(crate) fn compares(&self) -> bool {
        matches!(
            self.comparison(),
            Self::Unchanged | Self::NoMore(_) | Self::Retained
        )
    }

    /// Whether `held` passes against `before`, none on a create.
    fn compared(&self, held: &Value, before: Option<&Value>) -> Result<bool, String> {
        let Some(before) = before else {
            return Ok(matches!(self, Self::Retained));
        };
        Ok(match self {
            Self::Unchanged => same(held, before),
            Self::Spelled(test, _) => test.compared(&formed(held), Some(&formed(before)))?,
            Self::NoMore(pattern) => {
                counted(held, pattern.as_ref())? <= counted(before, pattern.as_ref())?
            }
            _ => {
                let sorted = |value: &Value| {
                    let mut lines = texts(value);
                    lines.sort_unstable();
                    lines
                };
                let mut left = sorted(held).into_iter().peekable();
                // both sorted: every earlier line must meet its own copy
                sorted(before).iter().all(|line| {
                    while left.next_if(|held| held < line).is_some() {}
                    left.next_if_eq(line).is_some()
                })
            }
        })
    }
}

/// Whether, in the trail `held`, the last of the events `last` comes after the last `after` event, or no `after` ever
/// happened. An event with states counts only when the step before it left the machine in one of them.
fn last_after(held: &Value, last: &[(String, Vec<String>)], after: &str) -> bool {
    let trail = held.as_array().map_or(&[][..], Vec::as_slice);
    let Some(launched) = trail.iter().rposition(|step| step["event"] == after) else {
        return true;
    };
    let counts = |at: usize| {
        last.iter().any(|(event, from)| {
            let before = at.checked_sub(1).and_then(|at| trail[at]["state"].as_str());
            trail[at]["event"] == event.as_str()
                && (from.is_empty()
                    || before
                        .is_some_and(|held| from.iter().any(|state| form(state) == form(held))))
        })
    };
    (launched + 1..trail.len()).any(counts)
}

impl Block {
    pub(crate) fn compile(document: &Value, reads: &mut BTreeSet<Field>) -> Result<Self, String> {
        let Some(table) = document.as_object() else {
            return Err(format!("a block is an object, not {document}"));
        };
        if table.contains_key("subject") {
            return Self::test(table, reads);
        }
        let mut entries = table.iter();
        let (Some((name, Value::Array(items))), None) = (entries.next(), entries.next()) else {
            return Err(format!("a group is one key over a list, not {document}"));
        };
        let group = match name.as_str() {
            "all" => Self::All,
            "any" => Self::Any,
            "none" => Self::No,
            _ => return Err(format!("{name} is no block; known: all, any, none")),
        };
        let blocks = items.iter().map(|item| Self::compile(item, reads));
        Ok(group(blocks.collect::<Result<_, _>>()?))
    }

    fn test(table: &Map<String, Value>, reads: &mut BTreeSet<Field>) -> Result<Self, String> {
        let unknown = table
            .keys()
            .find(|key| !["subject", "field", "op", "value"].contains(&key.as_str()));
        if let Some(key) = unknown {
            return Err(format!("a test has no key {key}"));
        }
        let string = |key: &str| {
            let found = table.get(key).and_then(Value::as_str);
            found.ok_or_else(|| format!("a test needs a `{key}` that is text"))
        };
        let field = (string("subject")?.to_owned(), string("field")?.to_owned());
        let op = string("op")?;
        let value = table.get("value").cloned().unwrap_or_default();
        // a fixed-value field takes any spelling where a whole value is compared; a pattern reads text as written
        let whole = |test: fn(Value) -> Test, value: Value| {
            if fixed(&field) {
                Test::Spelled(Box::new(test(formed(&value))), value)
            } else {
                test(value)
            }
        };
        let pattern = |source: &Value| {
            let written = source
                .as_str()
                .ok_or_else(|| format!("{op} takes a regular expression"))?;
            Pattern::new(written)
                .map_err(|error| format!("{op} takes a regular expression: {error}"))
        };
        let test = match op {
            "is" => whole(Test::Is, value),
            "is_not" => whole(Test::IsNot, value),
            "in" => whole(Test::In, value),
            "has" => whole(Test::Has, value),
            "all_match" => {
                let written = value
                    .as_str()
                    .ok_or("all_match takes a regular expression")?;
                let compiled = Regex::new(written)
                    .map_err(|error| format!("all_match takes a regular expression: {error}"))?;
                Test::AllMatch(compiled)
            }
            "set" => Test::Set,
            "unset" => Test::Unset,
            "matches" => Test::Matches(pattern(&value)?),
            "no_match" => Test::NoMatch(pattern(&value)?),
            "at_least" => {
                let (count, matches) = match value.as_object() {
                    Some(table) => (table.get("count"), table.get("matches")),
                    None => (Some(&value), None),
                };
                let count = count
                    .and_then(Value::as_u64)
                    .ok_or("at_least takes a whole number, or `count` with `matches`")?;
                Test::AtLeast(count, matches.map(pattern).transpose()?)
            }
            "unchanged" => whole(|_| Test::Unchanged, value),
            "no_more" => Test::NoMore((!value.is_null()).then(|| pattern(&value)).transpose()?),
            "retained" => Test::Retained,
            "last_after" => Self::ordered(&value)?,
            op => return Err(format!("{op} is no test")),
        };
        if test.compares() {
            if field.0 != "task" {
                return Err(format!(
                    "{op} compares a field of `task`, not of `{}`",
                    field.0
                ));
            }
            reads.insert((BEFORE.to_owned(), field.1.clone()));
        }
        reads.insert(field.clone());
        Ok(Self::Test(field, test))
    }

    fn ordered(value: &Value) -> Result<Test, String> {
        let wrong = "last_after takes `last`, a list of `event` with optional `from`, and `after`";
        let after = value["after"].as_str().ok_or(wrong)?.to_owned();
        let last = value["last"]
            .as_array()
            .filter(|list| !list.is_empty())
            .ok_or(wrong)?
            .iter()
            .map(|each| {
                let event = each["event"].as_str().ok_or(wrong)?.to_owned();
                let from = each["from"].as_array().into_iter().flatten();
                let from = from.filter_map(Value::as_str).map(str::to_owned).collect();
                Ok((event, from))
            })
            .collect::<Result<_, &str>>()?;
        Ok(Test::LastAfter { last, after })
    }

    /// A test holds when any one record of its subject passes it; a subject with no record reads as one with no field.
    /// Every block of a group is judged, so what a condition reads does not depend on the order of its blocks.
    pub(crate) fn holds<S: Subjects + ?Sized>(&self, subjects: &S) -> Result<bool, String> {
        let count = |blocks: &[Self]| {
            blocks.iter().try_fold(0, |held, block| {
                block.holds(subjects).map(|holds| held + usize::from(holds))
            })
        };
        Ok(match self {
            Self::All(blocks) => count(blocks)? == blocks.len(),
            Self::Any(blocks) => count(blocks)? > 0,
            Self::No(blocks) => count(blocks)? == 0,
            Self::Test((subject, field), test) => {
                let values = subjects.values(subject, field)?;
                if test.compares() {
                    let before = subjects.values(BEFORE, field)?;
                    let held = values.first().map_or(&Value::Null, AsRef::as_ref);
                    return test.compared(held, before.first().map(AsRef::as_ref));
                }
                if values.is_empty() {
                    return test.passes(&Value::Null);
                }
                for value in &values {
                    if test.passes(value)? {
                        return Ok(true);
                    }
                }
                false
            }
        })
    }
}

/// A group of blocks compiled on its own, which judges whatever reads its subjects.
#[derive(Debug)]
pub struct Group {
    root: Block,
    reads: BTreeSet<Field>,
}

impl Group {
    /// Compile `document`.
    ///
    /// # Errors
    ///
    /// Why `document` is no condition.
    pub fn new(document: &Value) -> Result<Self, String> {
        let mut reads = BTreeSet::new();
        let root = Block::compile(document, &mut reads)?;
        Ok(Self { root, reads })
    }

    /// The fields the group reads.
    #[must_use]
    pub fn reads(&self) -> &BTreeSet<Field> {
        &self.reads
    }

    /// Whether the group holds on what `subjects` reads.
    ///
    /// # Errors
    ///
    /// Why it could not be judged: a read that failed or a pattern that gave up.
    pub fn holds<S: Subjects + ?Sized>(&self, subjects: &S) -> Result<bool, String> {
        self.root.holds(subjects)
    }
}

/// One compiled condition.
struct Condition {
    root: Block,
    reads: BTreeSet<Field>,
}

/// Compiled conditions, each known by the number [`Conditions::add`] gave it.
#[derive(Default)]
pub struct Conditions {
    held: Vec<Condition>,
    readers: HashMap<Field, Vec<usize>>,
}

impl Conditions {
    /// Compile `document` into the set and return its number.
    ///
    /// # Errors
    ///
    /// Why `document` is no condition: an unknown block, or a test whose parameters it cannot read.
    pub fn add(&mut self, document: &Value) -> Result<usize, String> {
        let mut reads = BTreeSet::new();
        let root = Block::compile(document, &mut reads)?;
        let number = self.held.len();
        for field in &reads {
            self.readers.entry(field.clone()).or_default().push(number);
        }
        self.held.push(Condition { root, reads });
        Ok(number)
    }

    /// The fields condition `number` reads.
    #[must_use]
    pub fn reads(&self, number: usize) -> Option<&BTreeSet<Field>> {
        self.held.get(number).map(|condition| &condition.reads)
    }

    /// Whether condition `number` holds on `facts`, each subject's records by its name. One whose pattern gives up
    /// does not hold.
    #[must_use]
    pub fn holds(&self, number: usize, facts: &Map<String, Value>) -> bool {
        self.held
            .get(number)
            .is_some_and(|condition| condition.root.holds(facts).unwrap_or(false))
    }

    /// Judge the conditions that read `field`, and no other, each as `(number, holds)`.
    #[must_use]
    pub fn changed(&self, field: &Field, facts: &Map<String, Value>) -> Vec<(usize, bool)> {
        let readers = self.readers.get(field).map_or(&[][..], Vec::as_slice);
        readers
            .iter()
            .map(|&number| (number, self.holds(number, facts)))
            .collect()
    }
}
