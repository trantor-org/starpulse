//! Scheduler's setting rules for Python. Values cross as JSON text and each answer is the columns to keep, as JSON; a
//! `ValueError` holds the refusal's words. This module opens no store.

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use serde_json::{Map, Value};
use starpulse_scheduler::{Invalid, Stop, scheduler};

fn refused(invalid: Invalid) -> PyErr {
    PyValueError::new_err(invalid.error)
}

fn read<T: serde::de::DeserializeOwned>(text: &str) -> PyResult<T> {
    serde_json::from_str(text).map_err(|error| PyValueError::new_err(error.to_string()))
}

fn written(columns: &Map<String, Value>) -> PyResult<String> {
    serde_json::to_string(columns).map_err(|error| PyValueError::new_err(error.to_string()))
}

/// The change that selects the harness `value` names; `can_start(name)` judges whether it starts sessions.
#[pyfunction]
fn harness(value: &str, can_start: &Bound<'_, PyAny>) -> PyResult<String> {
    let mut raised = None;
    let judged = scheduler::harness(&read(value)?, |name| {
        Ok(can_start
            .call1((name,))
            .and_then(|answer| answer.is_truthy())
            .unwrap_or_else(|error| {
                raised = Some(error);
                false
            }))
    });
    match (raised, judged) {
        (Some(error), _) => Err(error),
        (None, Ok(columns)) => written(&columns),
        (None, Err(Stop::Invalid(invalid))) => Err(refused(invalid)),
        (None, Err(_)) => unreachable!("judging a harness reads no store"),
    }
}

/// The change that keeps `cap` as `harness`'s, or with null clears it.
#[pyfunction]
fn session_cap(harness: &str, cap: &str) -> PyResult<String> {
    written(&scheduler::session_cap(harness, &read(cap)?).map_err(refused)?)
}

/// The changes that keep each of `limits`, or with null clear it.
#[pyfunction]
fn limits(limits: &str) -> PyResult<String> {
    written(&scheduler::limits(&read(limits)?).map_err(refused)?)
}

/// The changes that keep `window` as the quiet hours, or with null clear them.
#[pyfunction]
fn quiet_hours(window: &str) -> PyResult<String> {
    written(&scheduler::quiet_hours(&read(window)?).map_err(refused)?)
}

/// The words that refuse a session cap JSON has no form for, which `shown` spells.
#[pyfunction]
fn cap_refusal(shown: &str) -> String {
    scheduler::cap_refusal(shown).error
}

/// The words that refuse a `name` limit JSON has no form for, which `shown` spells.
#[pyfunction]
fn limit_refusal(name: &str, shown: &str) -> String {
    scheduler::limit_refusal(name, shown).error
}

/// The module's name is the interface's, `_starpulse_scheduler.pyi`.
#[pymodule(name = "_starpulse_scheduler")]
fn scheduler_verdicts(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_function(wrap_pyfunction!(harness, module)?)?;
    module.add_function(wrap_pyfunction!(session_cap, module)?)?;
    module.add_function(wrap_pyfunction!(limits, module)?)?;
    module.add_function(wrap_pyfunction!(quiet_hours, module)?)?;
    module.add_function(wrap_pyfunction!(cap_refusal, module)?)?;
    module.add_function(wrap_pyfunction!(limit_refusal, module)?)
}
