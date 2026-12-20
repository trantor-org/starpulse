//! A compiled machine run through its events, and where its points are by the roles it declares: the twin of
//! `machine_engine/model/runner.py` and of `machine_engine/model/state_roles.py`.

use serde_json::{Map, Value, json};

use crate::machine::{Machine, State, Transition};

/// Equal as Python compares the two: a boolean is the number 1 or 0.
#[expect(clippy::float_cmp, reason = "Python compares the numbers exactly")]
fn equal(one: &Value, other: &Value) -> bool {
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
fn field_matches(when: &Value, facts: &Map<String, Value>) -> bool {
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

impl Machine {
    fn state(&self, id: &str) -> Option<&State> {
        self.states.iter().find(|state| state.id == id)
    }

    /// The events `state` takes for `facts`, in declaration order.
    pub fn enabled_events(&self, state: &str, facts: &Map<String, Value>) -> Vec<&str> {
        let mut events: Vec<&str> = Vec::new();
        for transition in self
            .state(state)
            .map_or(&[][..], |state| &state.transitions)
        {
            if transition.allows(facts) && !events.contains(&transition.event.as_str()) {
                events.push(&transition.event);
            }
        }
        events
    }

    /// Where `event` takes `state`: its first transition that `facts` allow, or `None` for an event it cannot take.
    pub fn send(&self, state: &str, event: &str, facts: &Map<String, Value>) -> Option<&str> {
        let transitions = &self.state(state)?.transitions;
        let taken = transitions
            .iter()
            .find(|t| t.event == event && t.allows(facts))?;
        Some(&taken.to)
    }

    /// The states by the point each holds, as `StateRoles.wire` sends them; `waits` is each state's watched facts.
    pub fn points(&self, waits: &Map<String, Value>) -> Value {
        let seen = |state: &State| !self.hidden.contains(&state.id);
        let holding = |role: &'static str| {
            self.states
                .iter()
                .filter(move |state| state.role.as_deref() == Some(role) && seen(state))
        };
        let first = |role: &'static str| holding(role).next().map(|state| state.id.as_str());
        let verifying = holding("working")
            .filter(|state| !self.rests.contains(&state.id))
            .nth(1)
            .map(|state| state.id.as_str());
        let waiting = waits
            .iter()
            .find(|(_, facts)| facts.get("criteria_met").is_some())
            .map(|(state, _)| state.as_str());
        let lanes: Vec<&str> = self
            .states
            .iter()
            .filter(|state| !matches!(state.role.as_deref(), Some("initial" | "final" | "done")))
            .filter(|state| !self.rests.contains(&state.id) && seen(state))
            .map(|state| state.id.as_str())
            .collect();
        let busy = [
            first("initial"),
            first("working"),
            verifying,
            first("review"),
        ];
        let mut startable: Vec<&str> = lanes
            .iter()
            .copied()
            .filter(|lane| !busy.contains(&Some(lane)))
            .collect();
        startable.sort_unstable();
        json!({
            "initial": first("initial"),
            "final": first("final"),
            "done": first("done"),
            "working": first("working"),
            "ready": first("ready"),
            "waiting": waiting,
            "review": first("review"),
            "verifying": verifying,
            "attention": first("attention"),
            "startable": startable,
            "lanes": lanes,
        })
    }
}
