//! Placing and folding machine events for Python. Each statement runs on the caller's connection, inside its
//! transaction, so this module opens no store. Documents cross as JSON text.

mod store;

use std::rc::Rc;

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use serde::{Deserialize, Serialize};
use serde_json::{Map, Value};
use starpulse_engine::Stop;
use starpulse_events::{Agent, Caller, Drawn, Event, Step};

use crate::store::{Connection, carried, stopped};

/// What Python raised, as a rule's stop carries it out to `stopped`.
fn kept<T>(result: PyResult<T>) -> Result<T, Stop> {
    result.map_err(|error| Stop::Store(carried(error)))
}

fn parsed<'a, T: Deserialize<'a>>(text: &'a str) -> PyResult<T> {
    serde_json::from_str(text).map_err(|error| PyValueError::new_err(error.to_string()))
}

/// A machine the caller draws: `target(state, event)`, `sourced` and its `(state, machine)` `links`.
struct Table {
    machine: Py<PyAny>,
    sourced: bool,
    links: Vec<(String, String)>,
}

impl Table {
    fn read(machine: &Bound<'_, PyAny>) -> PyResult<Self> {
        Ok(Self {
            sourced: machine.getattr("sourced")?.extract()?,
            links: machine.getattr("links")?.extract()?,
            machine: machine.clone().unbind(),
        })
    }
}

impl Drawn for Table {
    fn target(&self, current: Option<&str>, event: &str) -> Result<Option<String>, Stop> {
        kept(Python::attach(|py| {
            let target = self.machine.call_method1(py, "target", (current, event))?;
            target.extract(py)
        }))
    }

    fn sourced(&self) -> bool {
        self.sourced
    }

    fn links(&self) -> Vec<(&str, &str)> {
        self.links
            .iter()
            .map(|(state, machine)| (state.as_str(), machine.as_str()))
            .collect()
    }
}

/// The caller's `machines`: `drawn(name)`, `working()` and `is_key(task)`.
struct Machines<'a, 'py>(&'a Bound<'py, PyAny>);

impl Caller for Machines<'_, '_> {
    fn drawn(&mut self, name: &str) -> Result<Option<Rc<dyn Drawn>>, Stop> {
        let found = kept(self.0.call_method1("drawn", (name,)))?;
        if found.is_none() {
            return Ok(None);
        }
        Ok(Some(Rc::new(kept(Table::read(&found))?)))
    }

    fn working(&mut self) -> Result<Option<String>, Stop> {
        let working = self.0.call_method0("working");
        kept(working.and_then(|working| working.extract()))
    }

    fn is_key(&mut self, task: &str) -> Result<bool, Stop> {
        let is_key = self.0.call_method1("is_key", (task,));
        kept(is_key.and_then(|is_key| is_key.extract()))
    }
}

/// A task's row of a machine, as Python holds it.
#[derive(Deserialize, Serialize)]
struct Row {
    state: Option<String>,
    steps: i64,
    trail: Vec<Entered>,
}

/// One step of its trail: an `id` and `data` only where it has them.
#[derive(Deserialize, Serialize)]
struct Entered {
    state: String,
    event: String,
    at: f64,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    id: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    data: Option<Value>,
}

impl From<Row> for Agent {
    fn from(row: Row) -> Self {
        Self {
            state: row.state,
            steps: row.steps,
            trail: row
                .trail
                .into_iter()
                .map(|step| Step {
                    state: step.state,
                    event: step.event,
                    at: step.at,
                    id: step.id,
                    data: step.data,
                })
                .collect(),
        }
    }
}

impl From<Agent> for Row {
    fn from(agent: Agent) -> Self {
        Self {
            state: agent.state,
            steps: agent.steps,
            trail: agent
                .trail
                .into_iter()
                .map(|step| Entered {
                    state: step.state,
                    event: step.event,
                    at: step.at,
                    id: step.id,
                    data: step.data,
                })
                .collect(),
        }
    }
}

/// `starpulse_events::place` on the connection `db`.
#[pyfunction]
fn place(
    db: &Bound<'_, PyAny>,
    machines: &Bound<'_, PyAny>,
    event_id: &str,
    fields: &str,
) -> PyResult<()> {
    let fields: Map<String, Value> = parsed(fields)?;
    let mut machines = Machines(machines);
    starpulse_events::place(&Connection(db), &mut machines, event_id, &fields).map_err(stopped)
}

/// `starpulse_events::restate_phase` on the connection `db`.
#[pyfunction]
fn restate_phase(db: &Bound<'_, PyAny>, machines: &Bound<'_, PyAny>, key: &str) -> PyResult<()> {
    let mut machines = Machines(machines);
    starpulse_events::restate_phase(&Connection(db), &mut machines, key).map_err(stopped)
}

/// `starpulse_events::save` of the row `agent`, on the connection `db`.
#[pyfunction]
fn save(db: &Bound<'_, PyAny>, machine: &str, task: &str, at: f64, agent: &str) -> PyResult<()> {
    let agent: Row = parsed(agent)?;
    starpulse_events::save(&Connection(db), machine, task, at, &agent.into()).map_err(stopped)
}

/// `starpulse_events::fold` of one event into the row `before`, none for a task with no row: the row it leaves, or None
/// when it takes no step.
#[pyfunction]
fn fold(
    before: Option<&str>,
    drawn: &Bound<'_, PyAny>,
    event_id: String,
    event: String,
    at: f64,
    data: Option<&str>,
) -> PyResult<Option<String>> {
    let before = before.map(parsed::<Row>).transpose()?;
    let event = Event {
        event_id,
        event,
        at,
        data: data.map(parsed).transpose()?,
    };
    let folded = starpulse_events::fold(
        before.map(Agent::from).unwrap_or_default(),
        &Table::read(drawn)?,
        event,
    )
    .map_err(stopped)?;
    folded
        .map(|agent| serde_json::to_string(&Row::from(agent)))
        .transpose()
        .map_err(|error| PyValueError::new_err(error.to_string()))
}

/// The module's name is the interface's, `_starpulse_events.pyi`.
#[pymodule(name = "_starpulse_events")]
fn events_extension(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add("TRAIL", starpulse_events::TRAIL)?;
    module.add("TRAIL_SOURCED", starpulse_events::TRAIL_SOURCED)?;
    module.add_function(wrap_pyfunction!(place, module)?)?;
    module.add_function(wrap_pyfunction!(restate_phase, module)?)?;
    module.add_function(wrap_pyfunction!(save, module)?)?;
    module.add_function(wrap_pyfunction!(fold, module)?)
}
