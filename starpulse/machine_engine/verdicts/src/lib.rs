//! The machine rules for Python. Documents, tables and facts cross as JSON text.

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use serde_json::{Map, Value};
use starpulse_machine::{Field, Guard, Overlap, State};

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

/// Whether the guard block `when` holds on `facts`. The exported name is one the base's sources import when
/// `ci/removed_fields.py` renders them over this build, so a rename here stops that render.
#[pyfunction]
fn field_matches(when: &str, facts: &str) -> PyResult<bool> {
    let guard = Guard::try_from(parsed::<Value>(when)?).map_err(PyValueError::new_err)?;
    Ok(guard.holds(&parsed(facts)?).unwrap_or(false))
}

#[pyfunction]
fn overlap(one: &str, other: &str, one_record: Vec<String>) -> PyResult<Option<bool>> {
    let (one, other) = (parsed::<Value>(one)?, parsed::<Value>(other)?);
    let one_record = one_record.into_iter().collect();
    let found =
        starpulse_machine::overlap(&one, &other, &one_record).map_err(PyValueError::new_err)?;
    Ok((found != Overlap::Never).then_some(found == Overlap::Surely))
}

/// Conditions compiled once, each known by the number `add` gave it; facts are each subject's records by its name.
#[pyclass]
#[derive(Default)]
struct Conditions(starpulse_machine::Conditions);

#[pymethods]
impl Conditions {
    #[new]
    fn new() -> Self {
        Self::default()
    }

    fn add(&mut self, condition: &str) -> PyResult<usize> {
        self.0
            .add(&parsed::<Value>(condition)?)
            .map_err(PyValueError::new_err)
    }

    /// The `(subject, field)` pairs condition `number` reads.
    fn reads(&self, number: usize) -> Vec<Field> {
        let reads = self.0.reads(number);
        reads.map_or_else(Vec::new, |fields| fields.iter().cloned().collect())
    }

    fn holds(&self, number: usize, facts: &str) -> PyResult<bool> {
        Ok(self.0.holds(number, &parsed(facts)?))
    }

    /// Judge the conditions that read `field` of `subject`, and no other, each as `(number, holds)`.
    fn changed(&self, subject: String, field: String, facts: &str) -> PyResult<Vec<(usize, bool)>> {
        Ok(self.0.changed(&(subject, field), &parsed(facts)?))
    }
}

#[pymodule(name = "_starpulse_machines")]
fn machines(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_class::<Conditions>()?;
    module.add_class::<Runner>()?;
    module.add_function(wrap_pyfunction!(read, module)?)?;
    module.add_function(wrap_pyfunction!(checked, module)?)?;
    module.add_function(wrap_pyfunction!(compiled, module)?)?;
    module.add_function(wrap_pyfunction!(field_matches, module)?)?;
    module.add_function(wrap_pyfunction!(overlap, module)?)
}
