//! The machines events are placed on: a machine's active version in the store, else the packaged file of a machine
//! StarPulse itself draws.

use std::rc::Rc;

use rusqlite::{Connection, OptionalExtension};
pub(crate) use starpulse_machine::Drawn;

use crate::pattern::Pattern;
use crate::writes::Stop;

/// The machines no store version need hold.
const PACKAGED: [(&str, &str); 3] = [
    ("ci", include_str!(concat!(env!("OUT_DIR"), "/ci.yaml"))),
    (
        "harness",
        include_str!(concat!(env!("OUT_DIR"), "/harness.yaml")),
    ),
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

pub(crate) struct Machines {
    compiled: starpulse_machine::Machines,
    /// The task key pattern last asked about.
    keys: Option<(String, Pattern)>,
}

impl Default for Machines {
    fn default() -> Self {
        Self {
            compiled: starpulse_machine::Machines::new(&PACKAGED, &HISTORY_ONLY),
            keys: None,
        }
    }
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
        if let Some(drawn) = self.compiled.held(name, hash) {
            return Ok(Some(drawn));
        }
        let text = match &active {
            Some((_, version)) => db
                .prepare_cached("SELECT document FROM machine_versions WHERE id = ?1")?
                .query_row([version], |row| row.get::<_, String>(0))?,
            None => match self.compiled.packaged(name) {
                Some(text) => text.to_owned(),
                None => return Ok(None),
            },
        };
        let drawn = self.compiled.keep(name, hash, &text);
        drawn.map(Some).map_err(Stop::Malformed)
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
        self.compiled.drawn_only(name).map_err(Stop::Malformed)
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
