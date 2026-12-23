//! Harness's settings rule for Python's config parsing. Documents cross as JSON text; this module opens no store.

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use starpulse_harness::harness;

/// The rows the config `raw` declares, as JSON; a `ValueError` says what is wrong with it.
#[pyfunction]
fn parse(raw: &str) -> PyResult<String> {
    let raw =
        serde_json::from_str(raw).map_err(|error| PyValueError::new_err(error.to_string()))?;
    let config = harness::parse(&raw).map_err(PyValueError::new_err)?;
    serde_json::to_string(&config).map_err(|error| PyValueError::new_err(error.to_string()))
}

/// The module's name is the interface's, `_starpulse_harness.pyi`.
#[pymodule(name = "_starpulse_harness")]
fn harness_verdicts(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_function(wrap_pyfunction!(parse, module)?)
}
