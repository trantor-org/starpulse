//! The machine rules for Python. Documents, tables and facts cross as JSON text.

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use serde_json::{Map, Value};
use starpulse_machine::State;

fn parsed<'a, T: serde::Deserialize<'a>>(text: &'a str) -> PyResult<T> {
    serde_json::from_str(text).map_err(|error| PyValueError::new_err(error.to_string()))
}

/// A machine's states, run one event at a time.
#[pyclass(frozen)]
struct Runner(Vec<State>);

#[pymethods]
impl Runner {
    #[new]
    fn new(states: &str) -> PyResult<Self> {
        Ok(Self(parsed(states)?))
    }

    fn enabled_events(&self, state: &str, facts: &str) -> PyResult<Vec<&str>> {
        let facts: Map<String, Value> = parsed(facts)?;
        Ok(starpulse_machine::enabled_events(&self.0, state, &facts))
    }

    fn send(&self, state: &str, event: &str, facts: &str) -> PyResult<Option<&str>> {
        let facts: Map<String, Value> = parsed(facts)?;
        Ok(starpulse_machine::send(&self.0, state, event, &facts))
    }
}

#[pyfunction]
fn read(text: &str) -> String {
    starpulse_machine::read(text)
}

#[pyfunction]
fn checked(document: &str) -> String {
    starpulse_machine::checked(document)
}

#[pyfunction]
fn compiled(document: &str) -> String {
    starpulse_machine::compiled(document)
}

#[pyfunction]
fn field_matches(when: &str, facts: &str) -> PyResult<bool> {
    Ok(starpulse_machine::field_matches(
        &parsed::<Value>(when)?,
        &parsed(facts)?,
    ))
}

#[pymodule(name = "_starpulse_machines")]
fn machines(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_class::<Runner>()?;
    module.add_function(wrap_pyfunction!(read, module)?)?;
    module.add_function(wrap_pyfunction!(checked, module)?)?;
    module.add_function(wrap_pyfunction!(compiled, module)?)?;
    module.add_function(wrap_pyfunction!(field_matches, module)?)
}
