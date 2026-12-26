//! A compiled machine's states run through events, one at a time from whichever state the caller holds.

use serde_json::{Map, Value};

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

/// Whether every field `when` lists matches `facts`: the grammar a guard's `when:` uses.
#[must_use]
pub fn field_matches(when: &Value, facts: &Map<String, Value>) -> bool {
    let holds = |(name, rule): (&String, &Value)| {
        let value = facts.get(name);
        if let Some(exists) = rule.get("exists") {
            return exists.as_bool() == Some(value.is_some());
        }
        let Some(value) = value else {
            return false;
        };
        match rule.get("equals") {
            Some(wanted) => equal(value, wanted),
            None => rule["in"]
                .as_array()
                .is_some_and(|among| among.iter().any(|each| equal(value, each))),
        }
    };
    when.as_object()
        .is_some_and(|fields| fields.iter().all(holds))
}

impl Transition {
    fn allows(&self, facts: &Map<String, Value>) -> bool {
        self.when
            .as_ref()
            .is_none_or(|when| field_matches(when, facts))
            && self
                .unless
                .as_ref()
                .is_none_or(|unless| !field_matches(unless, facts))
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
