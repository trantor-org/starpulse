//! Pulls' write rules for Python. Records cross as JSON text, the form the writer is sent, and what a rule reads beyond
//! them is passed in by the caller: this module opens no store.

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use serde::Serialize;
use serde::de::DeserializeOwned;
use serde_json::Value;
use starpulse_engine::Stop;
use starpulse_pulls::pulls::{self, Held, Pull};

fn parsed<T: DeserializeOwned>(text: &str) -> PyResult<T> {
    serde_json::from_str(text).map_err(|error| PyValueError::new_err(error.to_string()))
}

fn spelled(value: &impl Serialize) -> PyResult<String> {
    serde_json::to_string(value).map_err(|error| PyValueError::new_err(error.to_string()))
}

fn refused(stop: Stop) -> PyErr {
    PyValueError::new_err(match stop {
        Stop::Malformed(message) => message,
        Stop::Invalid(_) | Stop::Store(_) => "the pull request did not read".to_owned(),
    })
}

/// The pull request as it may be saved over the stored one, `None` when it may not.
#[pyfunction]
#[pyo3(signature = (pull, held=None))]
fn admitted(pull: &str, held: Option<&str>) -> PyResult<Option<String>> {
    let held = held.map(parsed::<Held>).transpose()?;
    let row = pulls::admitted(&parsed(pull)?, held.as_ref()).map_err(refused)?;
    row.as_ref().map(spelled).transpose()
}

/// Whether the stored pull request already is this one.
#[pyfunction]
#[pyo3(signature = (pull, held=None))]
fn unchanged(pull: &str, held: Option<&str>) -> PyResult<bool> {
    let held = held.map(parsed::<Held>).transpose()?;
    pulls::unchanged(&parsed::<Pull>(pull)?, held.as_ref()).map_err(refused)
}

/// The verdict record of a pull request in `state` with these working values.
#[pyfunction]
fn verdict(state: &str, fields: &str) -> PyResult<String> {
    spelled(&pulls::verdict(state, &parsed(fields)?).map_err(refused)?)
}

/// The one checks status of a pull request, of its stored `checks`, head, posted rollup and required checks.
#[pyfunction]
fn checks_verdict(state: &str, read: &str) -> PyResult<String> {
    let (checks, head, posted, required) = parsed::<(Value, Value, Value, Value)>(read)?;
    spelled(&pulls::checks_verdict(
        state, &checks, &head, &posted, &required,
    ))
}

#[pymodule(name = "_starpulse_pulls")]
fn pulls_verdicts(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_function(wrap_pyfunction!(admitted, module)?)?;
    module.add_function(wrap_pyfunction!(unchanged, module)?)?;
    module.add_function(wrap_pyfunction!(verdict, module)?)?;
    module.add_function(wrap_pyfunction!(checks_verdict, module)?)?;
    Ok(())
}
