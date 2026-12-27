//! Compiled machines, held once each: the version the caller read from its store, else a packaged file of a machine
//! StarPulse itself draws.

use std::collections::{HashMap, HashSet};
use std::rc::Rc;

use serde::Deserialize;
use serde_json::Value;

use crate::machine::Machine;

/// Packaged machine files by machine name.
type Files = &'static [(&'static str, &'static str)];

/// A link from a state to the machine that opens under it.
#[derive(Deserialize)]
pub struct Link {
    pub state: String,
    pub machine: String,
}

#[derive(Deserialize)]
struct Links {
    #[serde(default)]
    submachines: Vec<Link>,
}

pub struct Drawn {
    pub machine: Machine,
    pub links: Vec<Link>,
}

impl Drawn {
    /// Where `event` leaves a task now at `current`, or None when the machine declares it from there nowhere definite or
    /// declares it `unstepped`; a task in a final state may begin again from the initial one, by the `opener` alone where
    /// there is one.
    #[must_use]
    pub fn target(&self, current: Option<&str>, event: &str) -> Option<&str> {
        if self.machine.unstepped.iter().any(|name| name == event) {
            return None;
        }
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
        let again = opens && here.is_some_and(|state| self.machine.ends(&state.id));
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
    #[must_use]
    pub fn initial(&self) -> &str {
        let initial = self.machine.states.iter().find(|state| state.initial);
        initial.map_or("", |state| state.id.as_str())
    }

    /// The first state that holds `role`, the role the Board names working, and rests in none.
    #[must_use]
    pub fn working(&self, role: &str) -> Option<&str> {
        self.machine
            .states
            .iter()
            .find(|state| {
                state.role.as_deref() == Some(role) && !self.machine.rests.contains(&state.id)
            })
            .map(|state| state.id.as_str())
    }
}

pub struct Machines {
    /// The machines no store version need hold.
    packaged: Files,
    /// The machines only history draws: none of their events is placed on a task's row.
    history_only: Files,
    /// Each compiled machine by name, with the version hash it came from, empty for a packaged one.
    compiled: HashMap<String, (String, Rc<Drawn>)>,
    /// The compiled machines only history draws, kept apart so none is taken for one that places.
    drawn_only: HashMap<String, Rc<Drawn>>,
}

impl Machines {
    #[must_use]
    pub fn new(packaged: Files, history_only: Files) -> Self {
        Self {
            packaged,
            history_only,
            compiled: HashMap::new(),
            drawn_only: HashMap::new(),
        }
    }

    /// The machine `name` compiled from the version `hash`, when it is already held.
    #[must_use]
    pub fn held(&self, name: &str, hash: &str) -> Option<Rc<Drawn>> {
        let (from, drawn) = self.compiled.get(name)?;
        (from == hash).then(|| Rc::clone(drawn))
    }

    /// The packaged file of the machine `name`.
    #[must_use]
    pub fn packaged(&self, name: &str) -> Option<&'static str> {
        let found = self.packaged.iter().find(|(packaged, _)| *packaged == name);
        found.map(|(_, text)| *text)
    }

    /// Compile `text` and hold it as the machine `name` of the version `hash`, empty for a packaged file.
    ///
    /// # Errors
    /// Why `text` is no machine.
    pub fn keep(&mut self, name: &str, hash: &str, text: &str) -> Result<Rc<Drawn>, String> {
        let drawn =
            Rc::new(compile(text, !hash.is_empty()).map_err(|reason| failed(name, &reason))?);
        self.compiled
            .insert(name.to_owned(), (hash.to_owned(), Rc::clone(&drawn)));
        Ok(drawn)
    }

    /// The machine `name` only history draws, or None when `name` is no such machine.
    ///
    /// # Errors
    /// Why its packaged file is no machine.
    pub fn drawn_only(&mut self, name: &str) -> Result<Option<Rc<Drawn>>, String> {
        if let Some(drawn) = self.drawn_only.get(name) {
            return Ok(Some(Rc::clone(drawn)));
        }
        let Some((_, text)) = self.history_only.iter().find(|(only, _)| *only == name) else {
            return Ok(None);
        };
        let drawn = Rc::new(compile(text, false).map_err(|reason| failed(name, &reason))?);
        self.drawn_only.insert(name.to_owned(), Rc::clone(&drawn));
        Ok(Some(drawn))
    }
}

fn failed(name: &str, reason: &str) -> String {
    format!("machine {name} does not compile: {reason}")
}

/// `text` compiled: a stored version is JSON, a packaged file YAML.
fn compile(text: &str, stored: bool) -> Result<Drawn, String> {
    if !stored {
        let machine = Machine::parse(text).map_err(|refused| refused.error)?;
        return Ok(Drawn {
            machine,
            links: Vec::new(),
        });
    }
    let document: Value = serde_json::from_str(text).map_err(|error| error.to_string())?;
    let machine = Machine::parse_json(&document).map_err(|refused| refused.error)?;
    let links = Links::deserialize(document).map_err(|error| error.to_string())?;
    Ok(Drawn {
        machine,
        links: links.submachines,
    })
}
