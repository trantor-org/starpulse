//! Which rules of policies could move one task at once: one moment raises both hooks, a board state has a move for both
//! events, and their conditions can hold together.

use std::collections::{BTreeMap, BTreeSet};
use std::fmt;

use serde::Serialize;
use serde_json::{Map, Value, json};
use starpulse_machine::{Overlap, overlap};

use crate::refusal::truthy;

const BOARD: &str = "board";

/// A move the task actor's lane order makes by itself: the meaning of the lane it leaves, its condition and its event.
pub type OwnMove = (String, Value, String);

/// A rule of a policy that is on which moves a task: its action posts a board event.
#[derive(Clone, Serialize)]
pub struct Mover {
    pub policy: String,
    pub binding: String,
    #[serde(skip)]
    hook: Map<String, Value>,
    #[serde(skip)]
    condition: Value,
    #[serde(skip)]
    event: String,
}

/// Two rules that could move one task at once; `certain` is false where their tests cannot be compared.
#[derive(Serialize)]
pub struct Pair {
    pub first: Mover,
    pub second: Mover,
    certain: bool,
}

impl fmt::Display for Pair {
    fn fmt(&self, to: &mut fmt::Formatter<'_>) -> fmt::Result {
        let said = if self.certain {
            "overlap"
        } else {
            "possibly overlap"
        };
        let (one, two) = (&self.first, &self.second);
        write!(
            to,
            "{}/{} and {}/{} {said}",
            one.policy, one.binding, two.policy, two.binding
        )
    }
}

/// The lane the task actor reads as each meaning: the first shown state of the `board` with the role key a policy that
/// is on gives it.
fn meant_lanes<'a>(policies: &[&'a Value], board: Option<&'a Value>) -> BTreeMap<&'a str, &'a str> {
    let Some(states) = board.and_then(|board| board["states"].as_object()) else {
        return BTreeMap::new();
    };
    policies
        .iter()
        .filter(|policy| policy["on"].as_bool().unwrap_or_default())
        .filter_map(|policy| policy["roles"].as_object())
        .flatten()
        .filter_map(|(meaning, key)| {
            let (lane, _) = states
                .iter()
                .find(|(_, state)| state["role"] == *key && !truthy(&state["hidden"]))?;
            Some((meaning.as_str(), lane.as_str()))
        })
        .collect()
}

/// Whether a rule only words a move the task actor's lane order makes by itself out of its lane, so it adds no move.
fn only_words(binding: &Value, own_moves: &[OwnMove], lanes: &BTreeMap<&str, &str>) -> bool {
    let (hook, action) = (&binding["hook"], &binding["action"]);
    hook["point"] == "condition"
        && (truthy(&action["ask"]) || truthy(&action["reason"]))
        && own_moves.iter().any(|(meaning, condition, event)| {
            lanes
                .get(meaning.as_str())
                .is_some_and(|lane| hook["lane"] == *lane)
                && *condition == binding["condition"]
                && action["event"] == event.as_str()
        })
}

fn movers<'a>(
    policy: &'a Value,
    own_moves: &'a [OwnMove],
    lanes: &'a BTreeMap<&str, &str>,
) -> impl Iterator<Item = Mover> + 'a {
    let on = policy["on"].as_bool().unwrap_or_default();
    let bindings = policy["bindings"].as_array().filter(|_| on);
    bindings.into_iter().flatten().filter_map(move |binding| {
        let action = &binding["action"];
        if action["kind"] != "post_event"
            || action["machine"] != BOARD
            || only_words(binding, own_moves, lanes)
        {
            return None;
        }
        let condition = &binding["condition"];
        Some(Mover {
            policy: policy["name"].as_str()?.to_owned(),
            binding: binding["name"].as_str()?.to_owned(),
            hook: binding["hook"].as_object()?.clone(),
            condition: if condition.is_null() {
                json!({"all": []})
            } else {
                condition.clone()
            },
            event: action["event"].as_str()?.to_owned(),
        })
    })
}

/// The states `board` draws a move for `event` out of.
fn sources<'a>(board: &'a Value, event: &str) -> BTreeSet<&'a str> {
    let rows = board["events"][event].as_array();
    let mut found = BTreeSet::new();
    for row in rows.into_iter().flatten() {
        match &row["from"] {
            Value::Array(states) => found.extend(states.iter().filter_map(Value::as_str)),
            state => found.extend(state.as_str()),
        }
    }
    found
}

/// Whether two values are equal as Python compares them: `1`, `1.0` and `true` are one value.
fn alike(one: &Value, other: &Value) -> bool {
    let number = |value: &Value| match value {
        Value::Bool(flag) => Some(f64::from(u8::from(*flag))),
        value => value.as_f64(),
    };
    match (one, other) {
        (Value::Array(one), Value::Array(other)) => {
            one.len() == other.len() && one.iter().zip(other).all(|(a, b)| alike(a, b))
        }
        (Value::Object(one), Value::Object(other)) => {
            one.len() == other.len()
                && one
                    .iter()
                    .all(|(key, a)| other.get(key).is_some_and(|b| alike(a, b)))
        }
        _ => match (number(one), number(other)) {
            #[expect(clippy::float_cmp, reason = "equality as Python judges it")]
            (Some(one), Some(other)) => one == other,
            _ => one == other,
        },
    }
}

/// Whether one moment can raise a hook point both `one` and `other` match, or one edit raise both.
fn one_moment(one: &Map<String, Value>, other: &Map<String, Value>) -> bool {
    let same = |key: &str| alike(&one[key], &other[key]);
    if !same("point") {
        return false;
    }
    if one["point"] == "condition" {
        return same("lane");
    }
    if one["point"] == "task_change" && !same("field") {
        // one edit changes several fields; a failed action is a moment of its own
        return one["field"] != "failed_action" && other["field"] != "failed_action";
    }
    one.keys()
        .filter(|key| other.contains_key(*key))
        .all(|key| same(key))
}

/// None where the two cannot move one task at once, else whether they certainly can.
fn together(
    one: &Mover,
    other: &Mover,
    board: Option<&Value>,
    one_record: &BTreeSet<String>,
) -> Option<bool> {
    if !one_moment(&one.hook, &other.hook) {
        return None;
    }
    let mut hooks = one.hook.clone();
    hooks.extend(other.hook.clone());
    // two facts of one lane may hold together, and nothing compares their names
    let fact = |mover: &Mover| mover.hook.get("fact").cloned().unwrap_or_default();
    let comparable = alike(&fact(one), &fact(other));
    let mut first = one.condition.clone();
    if let Some(board) = board {
        let held = sources(board, &other.event);
        let mut states = sources(board, &one.event);
        states.retain(|state| held.contains(state));
        if hooks["point"] == "condition" {
            states.retain(|state| hooks["lane"] == *state);
        } else if hooks.get("machine").is_some_and(|name| name == BOARD)
            && let Some(to) = hooks.get("to")
        {
            // the move that raises it leaves the task there
            states.retain(|state| to == state);
        }
        if states.is_empty() {
            return None;
        }
        let among = json!({"subject": "task", "field": "status", "op": "in", "value": states});
        first = json!({"all": [first, among]});
    }
    // a stored condition that does not compile never runs
    match overlap(&first, &other.condition, one_record).ok()? {
        Overlap::Never => None,
        found => Some(found == Overlap::Surely && comparable),
    }
}

/// Each pair of rules among the `policies` that are on which could move one task at once on the `board` machine's
/// document, in the order the rules are listed. With `involving`, only the pairs holding a rule of that policy are
/// compared.
#[must_use]
pub fn overlaps(
    policies: &[&Value],
    board: Option<&Value>,
    one_record: &BTreeSet<String>,
    own_moves: &[OwnMove],
    involving: Option<&str>,
) -> Vec<Pair> {
    let lanes = meant_lanes(policies, board);
    let found: Vec<Mover> = policies
        .iter()
        .flat_map(|policy| movers(policy, own_moves, &lanes))
        .collect();
    let mut pairs = Vec::new();
    for (place, one) in found.iter().enumerate() {
        for other in &found[place + 1..] {
            if involving.is_some_and(|name| one.policy != name && other.policy != name) {
                continue;
            }
            if let Some(certain) = together(one, other, board, one_record) {
                pairs.push(Pair {
                    first: one.clone(),
                    second: other.clone(),
                    certain,
                });
            }
        }
    }
    pairs
}
