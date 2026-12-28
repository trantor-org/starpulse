//! A compiled machine's states run through events, one at a time from whichever state the caller holds.

use std::collections::BTreeSet;

use serde::{Deserialize, Serialize, Serializer};
use serde_json::{Map, Value};

use crate::condition::Block;
use crate::machine::{State, Transition};

/// Equal as Python compares the two: a boolean is the number 1 or 0.
#[expect(clippy::float_cmp, reason = "Python compares the numbers exactly")]
pub(crate) fn equal(one: &Value, other: &Value) -> bool {
    let number = |value: &Value| match value {
        Value::Bool(flag) => Some(f64::from(u8::from(*flag))),
        Value::Number(number) => number.as_f64(),
        _ => None,
    };
    match (one, other) {
        (Value::Array(a), Value::Array(b)) => {
            a.len() == b.len() && a.iter().zip(b).all(|(a, b)| equal(a, b))
        }
        (Value::Object(a), Value::Object(b)) => {
            a.len() == b.len()
                && a.iter()
                    .all(|(key, a)| b.get(key).is_some_and(|b| equal(a, b)))
        }
        _ => match (number(one), number(other)) {
            (Some(a), Some(b)) => a == b,
            _ => one == other,
        },
    }
}

/// A guard's group of blocks over the subject `event`, compiled as it is read.
#[derive(Debug, Deserialize)]
#[serde(try_from = "Value")]
pub struct Guard {
    written: Value,
    block: Block,
}

impl TryFrom<Value> for Guard {
    type Error = String;

    fn try_from(written: Value) -> Result<Self, String> {
        let block = Block::compile(&written, &mut BTreeSet::new())?;
        Ok(Self { written, block })
    }
}

impl Serialize for Guard {
    fn serialize<S: Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        self.written.serialize(serializer)
    }
}

impl Guard {
    /// Whether the group holds on an event that carries `facts`.
    ///
    /// # Errors
    ///
    /// Why it could not be judged: a pattern that gave up.
    pub fn holds(&self, facts: &Map<String, Value>) -> Result<bool, String> {
        let records = Value::Array(vec![Value::Object(facts.clone())]);
        let subjects = Map::from_iter([("event".to_owned(), records)]);
        self.block.holds(&subjects)
    }
}

impl Transition {
    /// A guard that could not be judged allows no move, whichever side it is on.
    fn allows(&self, facts: &Map<String, Value>) -> bool {
        self.when
            .as_ref()
            .is_none_or(|when| when.holds(facts) == Ok(true))
            && self
                .unless
                .as_ref()
                .is_none_or(|unless| unless.holds(facts) == Ok(false))
    }
}

fn leaving<'s>(states: &'s [State], id: &str) -> &'s [Transition] {
    let state = states.iter().find(|state| state.id == id);
    state.map_or(&[][..], |state| &state.transitions)
}

/// The events `state` takes for `facts`, in declaration order.
#[must_use]
pub fn enabled_events<'s>(
    states: &'s [State],
    state: &str,
    facts: &Map<String, Value>,
) -> Vec<&'s str> {
    let mut events: Vec<&str> = Vec::new();
    for transition in leaving(states, state) {
        if transition.allows(facts) && !events.contains(&transition.event.as_str()) {
            events.push(&transition.event);
        }
    }
    events
}

/// Where `event` takes `state`: its first transition that `facts` allow, or `None` for an event it cannot take.
#[must_use]
pub fn send<'s>(
    states: &'s [State],
    state: &str,
    event: &str,
    facts: &Map<String, Value>,
) -> Option<&'s str> {
    let taken = leaving(states, state)
        .iter()
        .find(|t| t.event == event && t.allows(facts))?;
    Some(&taken.to)
}
