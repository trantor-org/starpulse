//! Whether two conditions can hold at once, judged field by field over the values their tests allow.

use std::collections::{BTreeMap, BTreeSet};

use serde_json::{Map, Value};

use crate::condition::{Block, Field, Test};
use crate::spelling::spellings;

/// The most alternatives compared before the pair is left undecided: a save must answer at once.
const MOST: usize = 1024;

/// Whether two conditions can hold together, least first.
#[derive(Clone, Copy, Debug, Eq, Ord, PartialEq, PartialOrd)]
pub enum Overlap {
    /// No facts satisfy both.
    Never,
    /// A test compares values no candidate decides, such as two regular expressions.
    Possibly,
    /// Some facts satisfy both.
    Surely,
}

/// One test a set of facts must pass, or fail where the flag is set.
type Literal<'a> = (&'a Field, &'a Test, bool);

/// Whether the conditions `one` and `other` can hold on the same facts, a subject of `one_record` holding at most one
/// record and every other a list.
///
/// # Errors
///
/// Why either is no condition.
pub fn overlap(
    one: &Value,
    other: &Value,
    one_record: &BTreeSet<String>,
) -> Result<Overlap, String> {
    let mut reads = BTreeSet::new();
    let one = Block::compile(one, &mut reads)?;
    let other = Block::compile(other, &mut reads)?;
    let (Some(one), Some(other)) = (ways(&one, false), ways(&other, false)) else {
        return Ok(Overlap::Possibly);
    };
    if one.len() * other.len() > MOST {
        return Ok(Overlap::Possibly);
    }
    let both = one.iter().flat_map(|a| {
        let joined = other.iter().map(move |b| [a.as_slice(), b].concat());
        joined.map(|way| holds_together(&way, one_record))
    });
    Ok(both.max().unwrap_or(Overlap::Never))
}

/// The alternative sets of tests under which `block` holds, or fails where `failing`; None past [`MOST`].
fn ways(block: &Block, failing: bool) -> Option<Vec<Vec<Literal<'_>>>> {
    let (items, each, any) = match block {
        Block::Test(field, test) => return Some(vec![vec![(field, test, failing)]]),
        Block::All(items) => (items, failing, failing),
        Block::Any(items) => (items, failing, !failing),
        Block::No(items) => (items, !failing, failing),
    };
    let mut found: Vec<Vec<Literal<'_>>> = if any { Vec::new() } else { vec![Vec::new()] };
    for item in items {
        let next = ways(item, each)?;
        if any {
            found.extend(next);
        } else {
            if found.len() * next.len() > MOST {
                return None;
            }
            let joined = found.iter().flat_map(|held| {
                next.iter()
                    .map(move |more| [held.as_slice(), more].concat())
            });
            found = joined.collect();
        }
        if found.len() > MOST {
            return None;
        }
    }
    Some(found)
}

/// Whether some facts pass every test of `way`: the subjects are independent, so the hardest one decides.
fn holds_together(way: &[Literal<'_>], one_record: &BTreeSet<String>) -> Overlap {
    let mut subjects: BTreeMap<&str, Vec<Literal<'_>>> = BTreeMap::new();
    for literal in way {
        subjects.entry(&literal.0.0).or_default().push(*literal);
    }
    let found = subjects.iter().map(|(subject, tests)| {
        if one_record.contains(*subject) {
            in_one_record(tests)
        } else {
            any_records(tests)
        }
    });
    found.min().unwrap_or(Overlap::Surely)
}

/// Whether one record passes every test: each field takes one value.
fn in_one_record(tests: &[Literal<'_>]) -> Overlap {
    let mut fields: BTreeMap<&str, Vec<(&Test, bool)>> = BTreeMap::new();
    for (field, test, failing) in tests {
        fields.entry(&field.1).or_default().push((test, *failing));
    }
    let found = fields.values().map(|tests| one_value(tests));
    found.min().unwrap_or(Overlap::Surely)
}

/// Whether a list of records passes every test. A test holds when any record passes it, so each passing test needs a
/// record of its own, which fails every failing test; with no record, each test reads a field that holds nothing.
fn any_records(tests: &[Literal<'_>]) -> Overlap {
    let (failing, passing): (Vec<Literal<'_>>, Vec<Literal<'_>>) =
        tests.iter().partition(|literal| literal.2);
    let none = tests
        .iter()
        .all(|(_, test, failing)| test.passes(&Value::Null).is_ok_and(|held| held != *failing));
    if none {
        return Overlap::Surely;
    }
    let record = |wanted: Option<&Literal<'_>>| {
        let mut held = failing.clone();
        held.extend(wanted);
        in_one_record(&held)
    };
    if passing.is_empty() {
        return record(None);
    }
    let found = passing.iter().map(|wanted| record(Some(wanted)));
    found.min().unwrap_or(Overlap::Surely)
}

/// Whether some value of one field passes every test, tried over the values the tests name and ones they do not. A test
/// that names the value it takes leaves no other to try, unless it is text in any
/// spelling, so only without one is a regular expression undecided.
fn one_value(tests: &[(&Test, bool)]) -> Overlap {
    let found = candidates(tests).iter().any(|value| {
        tests
            .iter()
            .all(|(test, failing)| test.passes(value).is_ok_and(|held| held != *failing))
    });
    let named = tests.iter().any(|(test, failing)| {
        // a fixed value holds in more spellings than the ones tried
        let spelled = matches!(test, Test::Spelled(_, written) if holds_text(written));
        !spelled
            && matches!(
                (test.comparison(), failing),
                (Test::Is(_) | Test::In(_), false) | (Test::IsNot(_), true)
            )
    });
    let pattern = tests.iter().any(|(test, _)| {
        test.compares()
            || matches!(
                test,
                Test::AllMatch(_)
                    | Test::Matches(_)
                    | Test::NoMatch(_)
                    | Test::AtLeast(..)
                    | Test::LastAfter { .. }
            )
    });
    match (found, pattern && !named) {
        (true, _) => Overlap::Surely,
        (false, true) => Overlap::Possibly,
        (false, false) => Overlap::Never,
    }
}

fn holds_text(written: &Value) -> bool {
    match written {
        Value::String(_) => true,
        Value::Array(items) => items.iter().any(holds_text),
        _ => false,
    }
}

fn candidates(tests: &[(&Test, bool)]) -> Vec<Value> {
    let other = Value::from("\u{0}other");
    let mut found = vec![
        Value::Null,
        Value::from(true),
        Value::from(false),
        other.clone(),
        Value::Array(Vec::new()),
        Value::Object(Map::new()),
    ];
    // what a list field holds, one list for each spelling
    let mut lists: [Vec<Value>; 3] = Default::default();
    for (test, failing) in tests {
        let comparison = test.comparison();
        let (Test::Is(value) | Test::IsNot(value) | Test::In(value) | Test::Has(value)) =
            comparison
        else {
            continue;
        };
        let values = match test {
            Test::Spelled(_, written) => spellings(written),
            _ => [value.clone(), value.clone(), value.clone()],
        };
        match comparison {
            Test::In(_) => {
                let listed = values.iter().filter_map(Value::as_array).flatten();
                found.extend(listed.cloned());
            }
            Test::Has(_) if *failing => {}
            Test::Has(_) => {
                let each = lists.iter_mut().zip(values);
                each.for_each(|(held, value)| held.push(value));
            }
            _ => found.extend(values),
        }
    }
    for mut held in lists {
        found.push(Value::Array(held.clone()));
        held.push(other.clone());
        found.push(Value::Array(held));
    }
    found
}
