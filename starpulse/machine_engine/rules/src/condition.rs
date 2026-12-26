//! The one condition language: fixed blocks over the stored fields of each subject's records, compiled once, with an
//! index from each field to the conditions that read it.

use std::collections::{BTreeSet, HashMap};

use fancy_regex::Regex;
use serde_json::{Map, Value};

use crate::runner::equal;

/// A field of a subject, as `(subject, field)`.
pub type Field = (String, String);

/// One block: a group of blocks, or a test of one field.
pub(crate) enum Block {
    All(Vec<Block>),
    Any(Vec<Block>),
    No(Vec<Block>),
    Test(Field, Test),
}

pub(crate) enum Test {
    Is(Value),
    IsNot(Value),
    In(Value),
    Has(Value),
    AllMatch(Regex),
    Set,
    Unset,
}

impl Test {
    /// Whether the value `held` passes; a field its record lacks is held as null.
    pub(crate) fn passes(&self, held: &Value) -> Result<bool, fancy_regex::Error> {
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
                    if !pattern.is_match(text)? {
                        return Ok(false);
                    }
                }
                !items.is_empty()
            }
            Self::Set => set(),
            Self::Unset => !set(),
        })
    }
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
        let string = |key: &str| {
            let found = table.get(key).and_then(Value::as_str);
            found.ok_or_else(|| format!("a test needs a `{key}` that is text"))
        };
        let field = (string("subject")?.to_owned(), string("field")?.to_owned());
        let value = table.get("value").cloned().unwrap_or_default();
        let test = match string("op")? {
            "is" => Test::Is(value),
            "is_not" => Test::IsNot(value),
            "in" => Test::In(value),
            "has" => Test::Has(value),
            "all_match" => {
                let pattern = value
                    .as_str()
                    .ok_or("all_match takes a regular expression")?;
                let compiled = Regex::new(pattern)
                    .map_err(|error| format!("all_match takes a regular expression: {error}"))?;
                Test::AllMatch(compiled)
            }
            "set" => Test::Set,
            "unset" => Test::Unset,
            op => return Err(format!("{op} is no test")),
        };
        reads.insert(field.clone());
        Ok(Self::Test(field, test))
    }

    /// A test holds when any one record of its subject passes it; a subject with no record reads as one with no field.
    fn holds(&self, facts: &Map<String, Value>) -> Result<bool, fancy_regex::Error> {
        let count = |blocks: &[Self]| {
            blocks.iter().try_fold(0, |held, block| {
                block.holds(facts).map(|holds| held + usize::from(holds))
            })
        };
        Ok(match self {
            Self::All(blocks) => count(blocks)? == blocks.len(),
            Self::Any(blocks) => count(blocks)? > 0,
            Self::No(blocks) => count(blocks)? == 0,
            Self::Test((subject, field), test) => {
                let records = facts.get(subject).and_then(Value::as_array);
                match records.filter(|records| !records.is_empty()) {
                    None => test.passes(&Value::Null)?,
                    Some(records) => {
                        for record in records {
                            if test.passes(record.get(field).unwrap_or(&Value::Null))? {
                                return Ok(true);
                            }
                        }
                        false
                    }
                }
            }
        })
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
