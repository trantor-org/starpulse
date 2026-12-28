//! A machine's text loaded, checked and compiled to its tables. The page's drawing keys, cues and citations are
//! checked here and read from the document by their callers.

use std::collections::{BTreeSet, HashMap, HashSet};
use std::sync::LazyLock;

use serde::{Deserialize, Serialize};
use serde_json::{Map, Value, json};

use crate::runner::Guard;
use crate::schema::{self, Step};
use crate::yaml::{self, Kind, Node};
use starpulse_contracts::repr;

static SCHEMA: LazyLock<Value> = LazyLock::new(|| {
    serde_json::from_str(include_str!(concat!(
        env!("OUT_DIR"),
        "/machine.schema.json"
    )))
    .expect("the packaged schema is JSON")
});

/// Words that open a sentence, never a command.
const PROSE_HEADS: [&str; 15] = [
    "a", "an", "the", "each", "every", "any", "its", "their", "this", "that", "after", "before",
    "when", "once", "on",
];

/// Why a file is no machine: `line` is where in it, when a value of the file is to blame.
#[derive(Debug, Serialize)]
pub struct Refused {
    pub error: String,
    pub line: Option<u64>,
    /// The document of a file that read but was refused, when JSON holds all of it.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub written: Option<Value>,
}

pub(crate) fn refused(error: impl Into<String>) -> Refused {
    Refused {
        error: error.into(),
        line: None,
        written: None,
    }
}

fn at(line: u64, error: impl Into<String>) -> Refused {
    Refused {
        error: error.into(),
        line: Some(line),
        written: None,
    }
}

impl From<yaml::Fault> for Refused {
    fn from(fault: yaml::Fault) -> Self {
        Self {
            error: fault.message,
            line: fault.line,
            written: None,
        }
    }
}

#[derive(Debug, Deserialize, Serialize)]
pub struct Transition {
    pub event: String,
    pub to: String,
    #[serde(rename = "if")]
    pub when: Option<Guard>,
    pub unless: Option<Guard>,
}

#[derive(Debug, Deserialize, Serialize)]
pub struct State {
    pub id: String,
    #[serde(default)]
    pub initial: bool,
    #[serde(rename = "final", default)]
    pub terminal: bool,
    pub role: Option<String>,
    /// The transitions that leave it, in declaration order.
    pub transitions: Vec<Transition>,
}

#[derive(Debug, Serialize)]
pub struct Writer {
    pub actor: String,
    pub trigger: String,
}

/// A compiled machine: its states in the order the file lists them, and what the file says of each.
#[derive(Debug, Serialize)]
pub struct Machine {
    pub name: String,
    pub source: Option<String>,
    pub states: Vec<State>,
    /// Adapter event name to the machine event it moves.
    pub bindings: Map<String, Value>,
    /// Who fires each event.
    pub writers: HashMap<String, Vec<Writer>>,
    pub labels: Map<String, Value>,
    /// Each retired name of a state, by the state it became.
    pub aliases: Map<String, Value>,
    pub priorities: Map<String, Value>,
    pub hidden: Vec<String>,
    pub sles: Map<String, Value>,
    pub policy: Value,
    pub rests: Vec<String>,
    /// The `star_map` round event: the one event that begins a finished task again, where there is one.
    pub opener: Option<String>,
    /// The events only the history keeps: they move no state and take no step.
    pub unstepped: Vec<String>,
}

/// The line of the value at `path` in the file as composed, or of the deepest one on the way that is there.
fn line_of(document: Option<&Node>, path: &[Step]) -> u64 {
    let Some(mut node) = document else {
        return 1;
    };
    for step in path {
        let child = match (step, &node.kind) {
            // the spelling, as `_line_of` compares it: a cue's `on` is composed as `true`
            (Step::Key(name), Kind::Map(entries)) => entries
                .iter()
                .find(|(key, _)| key.spelled.as_deref() == Some(name))
                .map(|(_, value)| value),
            (Step::Index(index), Kind::Seq(items)) => items.get(*index),
            _ => None,
        };
        match child {
            Some(child) => node = child,
            None => break,
        }
    }
    node.line
}

fn key(name: &str) -> Step {
    Step::Key(name.to_owned())
}

/// The document `text` holds as written, and as composed, which keeps each value's line.
fn loaded(text: &str) -> Result<(Node, Option<Node>), Refused> {
    // Python reads a file with universal newlines
    let text = text.replace("\r\n", "\n").replace('\r', "\n");
    let composed = yaml::compose(&text)?;
    let mut document = match &composed {
        Some(node) => yaml::construct(node)?,
        None => Node {
            line: 1,
            kind: Kind::Null,
            spelled: None,
            mark: 0,
        },
    };
    spell_on(&mut document);
    Ok((document, composed))
}

/// The document `text` holds, checked against the schema.
pub(crate) fn document(text: &str) -> Result<Node, Refused> {
    let (document, composed) = loaded(text)?;
    match checked(&document, composed.as_ref()) {
        Ok(()) => Ok(document),
        Err(refused) => Err(Refused {
            written: document.is_json().then(|| document.to_json()),
            ..refused
        }),
    }
}

/// The document a parsed JSON `value` holds, checked against the schema.
pub(crate) fn document_json(value: &Value) -> Result<Node, Refused> {
    let document = Node::from_json(value);
    checked(&document, None)?;
    Ok(document)
}

/// Why the schema refuses `document`, if it does; `composed` is the text it was read from, where there is one.
fn checked(document: &Node, composed: Option<&Node>) -> Result<(), Refused> {
    let line = |path: &[Step]| line_of(composed, path);
    if document.get("subflows").is_some() {
        return Err(at(
            line(&[key("subflows")]),
            "`subflows:` is now `submachines:`; rename the key",
        ));
    }
    let watching: Vec<&str> = document
        .get("states")
        .map_or(&[][..], Node::entries)
        .iter()
        .filter(|(_, state)| state.get("waits").is_some())
        .filter_map(|(name, _)| name.as_str())
        .collect();
    if let Some(first) = watching.first() {
        return Err(at(
            line(&[key("states"), key(first), key("waits")]),
            format!(
                "states {} declare `waits:`, which the policy DB holds as watches (the `board-watches` policy)",
                listed(&watching)
            ),
        ));
    }
    if let Some(fault) = schema::refusal(&SCHEMA, document) {
        let named: Vec<String> = fault
            .path
            .iter()
            .map(|step| match step {
                Step::Key(name) => name.clone(),
                Step::Index(index) => index.to_string(),
            })
            .collect();
        let named = if named.is_empty() {
            "<root>".to_owned()
        } else {
            named.join("/")
        };
        return Err(at(line(&fault.path), format!("{named}: {}", fault.message)));
    }
    Ok(())
}

/// A cue's bare `on:` key is the word it is, though YAML 1.1 loads it as `true`.
fn spell_on(document: &mut Node) {
    let Kind::Map(entries) = &mut document.kind else {
        return;
    };
    let cues = entries
        .iter_mut()
        .find(|(key, _)| key.as_str() == Some("cues"));
    let Some((
        _,
        Node {
            kind: Kind::Seq(cues),
            ..
        },
    )) = cues
    else {
        return;
    };
    for cue in cues {
        let Kind::Map(entries) = &mut cue.kind else {
            continue;
        };
        for (key, _) in entries {
            if matches!(key.kind, Kind::Bool(true)) {
                key.kind = Kind::Str("on".to_owned());
            }
        }
    }
}

/// The pairs of the mapping `node` declares under `name`, each by its name, which the schema holds to a string.
fn named<'a>(node: &'a Node, name: &str) -> Vec<(&'a str, &'a Node)> {
    let entries = node.get(name).map_or(&[][..], Node::entries);
    entries
        .iter()
        .filter_map(|(key, value)| Some((key.as_str()?, value)))
        .collect()
}

fn flag(node: &Node, name: &str) -> bool {
    matches!(
        node.get(name).map(|value| &value.kind),
        Some(Kind::Bool(true))
    )
}

fn text<'a>(node: &'a Node, name: &str) -> &'a str {
    node.get(name).and_then(Node::as_str).unwrap_or_default()
}

/// The names under `key`: one name, or a list of them.
fn names(node: &Node) -> Vec<&str> {
    match node.as_str() {
        Some(name) => vec![name],
        None => node.items().iter().filter_map(Node::as_str).collect(),
    }
}

/// The names as a list, the way a refusal prints them.
fn listed(names: &[&str]) -> String {
    repr(&json!(names))
}

fn prose(trigger: &str) -> bool {
    let head = trigger.split_whitespace().next().unwrap_or_default();
    let lowered = head.to_lowercase();
    PROSE_HEADS.contains(&lowered.as_str())
        || head.is_empty()
        || !head
            .chars()
            .all(|letter| letter.is_alphanumeric() || "_./-".contains(letter))
}

/// The transitions of `state` that move a subject: an `unstepped` event is only recorded.
fn stepping<'a>(state: &'a State, unstepped: &'a [&str]) -> impl Iterator<Item = &'a Transition> {
    let moves = |transition: &&Transition| !unstepped.contains(&transition.event.as_str());
    state.transitions.iter().filter(moves)
}

/// The states of `sources` and every one that reaches them backwards, or forwards when `forwards`, by the transitions
/// whose event is not `unstepped`.
fn closure(
    states: &[State],
    unstepped: &[&str],
    sources: impl Iterator<Item = usize>,
    forwards: bool,
) -> HashSet<usize> {
    let places: HashMap<&str, usize> = states
        .iter()
        .enumerate()
        .map(|(at, state)| (state.id.as_str(), at))
        .collect();
    let mut reached: HashSet<usize> = sources.collect();
    loop {
        let before = reached.len();
        for (from, state) in states.iter().enumerate() {
            for transition in stepping(state, unstepped) {
                let to = places[transition.to.as_str()];
                let (known, next) = if forwards { (from, to) } else { (to, from) };
                if reached.contains(&known) {
                    reached.insert(next);
                }
            }
        }
        if reached.len() == before {
            return reached;
        }
    }
}

/// Refuse an unreachable state, a transition out of a final state, a dead end, or no way to finish.
fn check(states: &[State], unstepped: &[&str]) -> Result<(), Refused> {
    let ids = |keep: &dyn Fn(usize, &State) -> bool| -> Vec<&str> {
        let kept = states
            .iter()
            .enumerate()
            .filter(|(at, state)| keep(*at, state));
        kept.map(|(_, state)| state.id.as_str()).collect()
    };
    let initial = states.iter().position(|state| state.initial).into_iter();
    let reached = closure(states, unstepped, initial, true);
    let unreachable = ids(&|at, _| !reached.contains(&at));
    if !unreachable.is_empty() {
        return Err(refused(format!(
            "unreachable states, no route from the initial state: {}",
            listed(&unreachable)
        )));
    }
    let leaving = ids(&|_, state| state.terminal && !state.transitions.is_empty());
    if !leaving.is_empty() {
        return Err(refused(format!(
            "transitions leave final states: {}",
            listed(&leaving)
        )));
    }
    let stuck = ids(&|_, state| !state.terminal && stepping(state, unstepped).next().is_none());
    if !stuck.is_empty() {
        return Err(refused(format!(
            "states with no outgoing transition: {}",
            listed(&stuck)
        )));
    }
    let finals = states
        .iter()
        .enumerate()
        .filter(|(_, state)| state.terminal)
        .map(|(at, _)| at);
    let finishing = closure(states, unstepped, finals, false);
    let unfinished = ids(&|at, _| !finishing.contains(&at));
    if !finishing.is_empty() && !unfinished.is_empty() {
        return Err(refused(format!(
            "states with no path to a final state: {}",
            listed(&unfinished)
        )));
    }
    Ok(())
}

impl Machine {
    /// Whether the machine marks `state` as an end: final, or one it names in `rests`.
    #[must_use]
    pub fn ends(&self, state: &str) -> bool {
        self.rests.iter().any(|rest| rest == state)
            || self
                .states
                .iter()
                .any(|each| each.id == state && each.terminal)
    }

    /// Check and compile the machine `text` declares.
    ///
    /// # Errors
    /// Why `text` is no machine.
    pub fn parse(text: &str) -> Result<Self, Refused> {
        Self::compile(&document(text)?)
    }

    /// Check and compile the machine a parsed JSON `document` declares.
    ///
    /// # Errors
    /// Why `document` is no machine.
    pub fn parse_json(document: &Value) -> Result<Self, Refused> {
        Self::compile(&document_json(document)?)
    }

    /// Compile a JSON `document` without the schema: a caller's it has already accepted, or a stored version an older
    /// schema accepted.
    ///
    /// # Errors
    /// Why `document` is no machine.
    pub fn accepted(document: &Value) -> Result<Self, Refused> {
        Self::compile(&Node::from_json(document))
    }

    fn compile(document: &Node) -> Result<Self, Refused> {
        let declared = named(document, "states");
        if declared
            .iter()
            .filter(|(_, state)| flag(state, "initial"))
            .count()
            != 1
        {
            return Err(refused("a machine needs exactly one initial state"));
        }
        let mut aliases = Map::new();
        for (name, state) in &declared {
            let retired = state.get("aliases").map_or(&[][..], Node::items);
            for old in retired.iter().filter_map(Node::as_str) {
                if flag(state, "initial") || aliases.insert(old.to_owned(), json!(name)).is_some() {
                    return Err(refused("an alias names one non-initial state, once"));
                }
            }
        }
        let events = named(document, "events");
        let known: HashSet<&str> = events.iter().map(|(event, _)| *event).collect();
        let bindings: Map<String, Value> = named(document, "bindings")
            .into_iter()
            .map(|(adapter, event)| (adapter.to_owned(), event.to_json()))
            .collect();
        let is_listed = |bound: &Value| bound.as_str().is_some_and(|event| known.contains(event));
        let mut unbound: Vec<&str> = bindings
            .values()
            .filter(|bound| !is_listed(bound))
            .filter_map(Value::as_str)
            .collect();
        if !unbound.is_empty() {
            unbound.sort_unstable();
            unbound.dedup();
            return Err(refused(format!(
                "bindings name events the machine lacks: {}",
                listed(&unbound)
            )));
        }

        let mut states: Vec<State> = declared
            .iter()
            .map(|(name, state)| {
                let initial = flag(state, "initial");
                let terminal = flag(state, "final");
                let role = match state.get("role").and_then(Node::as_str) {
                    _ if initial => Some(starpulse_contracts::role!(initial)),
                    None if terminal => Some(starpulse_contracts::role!(final)),
                    role => role,
                };
                State {
                    id: (*name).to_owned(),
                    initial,
                    terminal,
                    role: role.map(str::to_owned),
                    transitions: Vec::new(),
                }
            })
            .collect();
        let places: HashMap<&str, usize> = declared
            .iter()
            .enumerate()
            .map(|(at, (name, _))| (*name, at))
            .collect();
        for (event, transitions) in &events {
            for transition in transitions.items() {
                let sources = transition.get("from").map(names).unwrap_or_default();
                let to = text(transition, "to");
                if let Some(name) = sources
                    .iter()
                    .chain([&to])
                    .find(|name| !places.contains_key(**name))
                {
                    return Err(refused(format!(
                        "event {event} names undeclared state '{name}'"
                    )));
                }
                let guard = |name: &str| {
                    let written = transition.get(name).map(Node::to_json);
                    written
                        .map(Guard::try_from)
                        .transpose()
                        .map_err(|why| refused(format!("event {event} `{name}`: {why}")))
                };
                for source in sources {
                    states[places[source]].transitions.push(Transition {
                        event: (*event).to_owned(),
                        to: to.to_owned(),
                        when: guard("if")?,
                        unless: guard("unless")?,
                    });
                }
            }
        }

        let lacking = |names: &mut dyn Iterator<Item = &str>, what: &str| {
            let mut unknown: Vec<&str> = names.filter(|name| !known.contains(name)).collect();
            unknown.sort_unstable();
            if unknown.is_empty() {
                Ok(())
            } else {
                Err(refused(format!(
                    "{what} name events the machine lacks: {}",
                    listed(&unknown)
                )))
            }
        };
        let writers: HashMap<String, Vec<Writer>> = named(document, "writers")
            .into_iter()
            .map(|(event, declared)| {
                let writers = declared.items().iter().map(|writer| Writer {
                    actor: text(writer, "actor").to_owned(),
                    trigger: text(writer, "trigger").to_owned(),
                });
                (event.to_owned(), writers.collect())
            })
            .collect();
        lacking(&mut writers.keys().map(String::as_str), "writers")?;
        let finals: HashSet<&str> = states
            .iter()
            .filter(|state| state.terminal)
            .map(|state| state.id.as_str())
            .collect();
        let exits = states
            .iter()
            .flat_map(|state| &state.transitions)
            .filter(|t| finals.contains(t.to.as_str()));
        let exits: BTreeSet<&str> = exits.map(|exit| exit.event.as_str()).collect();
        let prosaic: Vec<String> = exits
            .into_iter()
            .filter_map(|event| {
                let declared = writers.get(event).map_or(&[][..], Vec::as_slice);
                let triggers: Vec<&str> = declared
                    .iter()
                    .filter(|writer| writer.actor == "agent" && prose(&writer.trigger))
                    .map(|writer| writer.trigger.as_str())
                    .collect();
                (!triggers.is_empty()).then(|| format!("'{event}': {}", listed(&triggers)))
            })
            .collect();
        if !prosaic.is_empty() {
            return Err(refused(format!(
                "agent writers of final events must name a command or tool, not prose: {{{}}}",
                prosaic.join(", ")
            )));
        }
        let cues = document.get("cues").map_or(&[][..], Node::items);
        lacking(&mut cues.iter().map(|cue| text(cue, "event")), "cues")?;
        let unstepped: Vec<&str> = document.get("unstepped").map(names).unwrap_or_default();
        lacking(&mut unstepped.iter().copied(), "unstepped")?;
        if let Some(star) = document.get("star_map") {
            let starts = star.get("starts").map_or(&[][..], Node::entries);
            let labels = star.get("labels").map_or(&[][..], Node::entries);
            let mut fired = starts
                .iter()
                .chain(labels)
                .filter_map(|(event, _)| event.as_str())
                .chain(star.get("round").and_then(Node::as_str));
            lacking(&mut fired, "star_map")?;
            if let Some(lens) = starts
                .iter()
                .filter_map(|(_, lens)| lens.as_str())
                .find(|lens| !places.contains_key(lens))
            {
                return Err(refused(format!(
                    "star_map names lenses the machine lacks: {}",
                    listed(&[lens])
                )));
            }
        }
        check(&states, &unstepped)?;

        let each = |value: &dyn Fn(&str, &Node) -> Option<Value>| -> Map<String, Value> {
            let kept = declared
                .iter()
                .filter_map(|(name, state)| Some(((*name).to_owned(), value(name, state)?)));
            kept.collect()
        };
        Ok(Self {
            name: text(document, "name").to_owned(),
            source: document
                .get("source")
                .and_then(Node::as_str)
                .map(str::to_owned),
            labels: each(&|name, state| {
                Some(
                    state
                        .get("label")
                        .map_or_else(|| json!(name), Node::to_json),
                )
            }),
            priorities: each(&|_, state| {
                Some(
                    state
                        .get("priority")
                        .map_or_else(|| json!(0), Node::to_json),
                )
            }),
            hidden: {
                let mut hidden: Vec<String> = declared
                    .iter()
                    .filter(|(_, state)| flag(state, "hidden"))
                    .map(|(name, _)| (*name).to_owned())
                    .collect();
                hidden.sort_unstable();
                hidden
            },
            sles: each(&|_, state| state.get("sle").map(Node::to_json)),
            policy: document
                .get("policy")
                .map_or_else(|| json!({}), Node::to_json),
            rests: document
                .get("rests")
                .map(names)
                .unwrap_or_default()
                .into_iter()
                .map(str::to_owned)
                .collect(),
            opener: document
                .get("star_map")
                .and_then(|star| star.get("round"))
                .and_then(Node::as_str)
                .map(str::to_owned),
            unstepped: unstepped.into_iter().map(str::to_owned).collect(),
            states,
            bindings,
            writers,
            aliases,
        })
    }
}
