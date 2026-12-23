//! Intake's write rules as a Python module.

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use serde_json::Value;
use starpulse_intake::adapters;

/// What stops the kind `adapter` running `settings` (JSON), None when it can.
#[pyfunction]
fn settings_fault(adapter: &str, settings: &str) -> PyResult<Option<String>> {
    let rules = adapters::rules(adapter)
        .ok_or_else(|| PyValueError::new_err(format!("no adapter is called {adapter}")))?;
    let settings: Value =
        serde_json::from_str(settings).map_err(|error| PyValueError::new_err(error.to_string()))?;
    Ok(match settings {
        Value::Object(settings) => rules(&settings).err(),
        _ => Some(format!("{adapter} settings must be an object")),
    })
}

/// The module's name is the interface's, `_starpulse_intake.pyi`.
#[pymodule(name = "_starpulse_intake")]
fn intake_verdicts(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_function(wrap_pyfunction!(settings_fault, module)?)?;
    Ok(())
}
