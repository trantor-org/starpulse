//! The machines events are placed on, compiled once each: a machine's active version in the store, else the packaged
//! file of a machine StarPulse itself draws.

use std::collections::{HashMap, HashSet};
use std::rc::Rc;

use rusqlite::{Connection, OptionalExtension};
use serde::Deserialize;
use serde_json::Value;

use crate::machine::Machine;
use crate::pattern::Pattern;
use crate::writes::Stop;

/// The machines no store version need hold.
const PACKAGED: [(&str, &str); 2] = [
    ("ci", include_str!(concat!(env!("OUT_DIR"), "/ci.yaml"))),
    (
        "task-actor",
        include_str!(concat!(env!("OUT_DIR"), "/task-actor.yaml")),
    ),
];

/// The machines only history draws: none of their events is placed on a task's row.
const HISTORY_ONLY: [(&str, &str); 2] = [
    (
        "pull-request",
        include_str!(concat!(env!("OUT_DIR"), "/pull-request.yaml")),
    ),
    (
        "milestone",
        include_str!(concat!(env!("OUT_DIR"), "/milestone.yaml")),
    ),
];

/// A link from a state to the machine that opens under it.
#[derive(Deserialize)]
pub(crate) struct Link {
    pub(crate) state: String,
    pub(crate) machine: String,
}

#[derive(Deserialize)]
struct Links {
    #[serde(default)]
    submachines: Vec<Link>,
}

pub(crate) struct Drawn {
    pub(crate) machine: Machine,
    pub(crate) links: Vec<Link>,
}

impl Drawn {
    /// Where `event` leaves a task now at `current`, or None when the machine declares it from there nowhere definite; a
    /// task in a final state may begin again from the initial one, by the `opener` alone where there is one.
    pub(crate) fn target(&self, current: Option<&str>, event: &str) -> Option<&str> {
        let states = &self.machine.states;
        let initial = states.iter().find(|state| state.initial)?;
        let here = states
            .iter()
            .find(|state| state.id == current.unwrap_or(&initial.id));
        let opens = self
            .machine
            .opener
            .as_deref()
            .is_none_or(|one| one == event);
        let again = opens
            && here.is_some_and(|state| state.terminal || self.machine.rests.contains(&state.id));
        let targets: HashSet<&str> = here
            .into_iter()
            .chain(again.then_some(initial))
            .flat_map(|state| &state.transitions)
            .filter(|transition| transition.event == event)
            .map(|transition| transition.to.as_str())
            .collect();
        (targets.len() == 1).then(|| targets.into_iter().next())?
    }

    /// The state a new subject stands in, empty for a machine that names none.
    pub(crate) fn initial(&self) -> &str {
        let initial = self.machine.states.iter().find(|state| state.initial);
        initial.map_or("", |state| state.id.as_str())
    }

    /// The first state that holds the `working` role.
    pub(crate) fn working(&self) -> Option<&str> {
        self.machine
            .states
            .iter()
            .find(|state| {
                state.role.as_deref() == Some("working") && !self.machine.rests.contains(&state.id)
            })
            .map(|state| state.id.as_str())
    }
}

#[derive(Default)]
pub(crate) struct Machines {
    /// Each compiled machine by name, with the version hash it came from, empty for a packaged one.
    compiled: HashMap<String, (String, Rc<Drawn>)>,
    /// The compiled machines only history draws, kept apart so none is taken for one that places.
    history_only: HashMap<String, Rc<Drawn>>,
    /// The task key pattern last asked about.
    keys: Option<(String, Pattern)>,
}

impl Machines {
    /// The machine `name`, or None when the store holds none and StarPulse packages none.
    pub(crate) fn drawn(&mut self, db: &Connection, name: &str) -> Result<Option<Rc<Drawn>>, Stop> {
        let active: Option<(String, String)> = db
            .prepare_cached(
                "SELECT v.hash, v.id FROM machines m JOIN machine_active a ON a.machine_id = m.id \
                 JOIN machine_versions v ON v.id = a.machine_version_id WHERE m.name = ?1",
            )?
            .query_row([name], |row| Ok((row.get(0)?, row.get(1)?)))
            .optional()?;
        let hash = active.as_ref().map_or("", |(hash, _)| hash);
        if let Some((from, drawn)) = self.compiled.get(name)
            && from == hash
        {
            return Ok(Some(Rc::clone(drawn)));
        }
        let text = match &active {
            Some((_, version)) => db
                .prepare_cached("SELECT document FROM machine_versions WHERE id = ?1")?
                .query_row([version], |row| row.get::<_, String>(0))?,
            None => match PACKAGED.iter().find(|(packaged, _)| *packaged == name) {
                Some((_, text)) => (*text).to_owned(),
                None => return Ok(None),
            },
        };
        let drawn = Rc::new(compile(&text, active.is_some()).map_err(|reason| {
            Stop::Malformed(format!("machine {name} does not compile: {reason}"))
        })?);
        self.compiled
            .insert(name.to_owned(), (hash.to_owned(), Rc::clone(&drawn)));
        Ok(Some(drawn))
    }

    /// The machine `name` as history draws it: `drawn`'s, else a packaged one only history draws.
    pub(crate) fn history(
        &mut self,
        db: &Connection,
        name: &str,
    ) -> Result<Option<Rc<Drawn>>, Stop> {
        if let Some(drawn) = self.drawn(db, name)? {
            return Ok(Some(drawn));
        }
        if let Some(drawn) = self.history_only.get(name) {
            return Ok(Some(Rc::clone(drawn)));
        }
        let Some((_, text)) = HISTORY_ONLY.iter().find(|(packaged, _)| *packaged == name) else {
            return Ok(None);
        };
        let drawn = Rc::new(compile(text, false).map_err(|reason| {
            Stop::Malformed(format!("machine {name} does not compile: {reason}"))
        })?);
        self.history_only.insert(name.to_owned(), Rc::clone(&drawn));
        Ok(Some(drawn))
    }

    /// Whether `task` is a whole key of the scheme `pattern` matches; any is, with no scheme.
    pub(crate) fn is_key(&mut self, pattern: Option<&str>, task: &str) -> Result<bool, Stop> {
        let Some(pattern) = pattern else {
            return Ok(true);
        };
        let held = match self.keys.take() {
            Some(held) if held.0 == pattern => held,
            _ => {
                let compiled =
                    Pattern::new(&format!(r"\A(?:{pattern})\Z")).map_err(Stop::Malformed)?;
                (pattern.to_owned(), compiled)
            }
        };
        let (_, keys) = self.keys.insert(held);
        keys.is_match(task).map_err(Stop::Malformed)
    }
}

/// `text` compiled: a stored version is JSON, written with `\u` escapes the YAML reader does not all take.
fn compile(text: &str, stored: bool) -> Result<Drawn, String> {
    if !stored {
        let machine = Machine::parse(text).map_err(|refused| refused.error)?;
        return Ok(Drawn {
            machine,
            links: Vec::new(),
        });
    }
    let document: Value = serde_json::from_str(text).map_err(|error| error.to_string())?;
    let machine = Machine::parse(&document.to_string()).map_err(|refused| refused.error)?;
    let links = Links::deserialize(document).map_err(|error| error.to_string())?;
    Ok(Drawn {
        machine,
        links: links.submachines,
    })
}
