//! The shared rows' write rules as a Python module.

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use starpulse_contracts::preferences;

/// The faults of the whole preference row `row`, as a JSON list; empty when it may be kept.
#[pyfunction]
fn preference_faults(row: &str) -> PyResult<String> {
    let row =
        serde_json::from_str(row).map_err(|error| PyValueError::new_err(error.to_string()))?;
    Ok(serde_json::Value::Array(preferences::faults(&row)).to_string())
}

/// The module's name is the interface's, `_starpulse_contracts.pyi`.
#[pymodule(name = "_starpulse_contracts")]
fn contracts_verdicts(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add("BUILTIN_PACKS", preferences::BUILTIN_PACKS.to_vec())?;
    module.add("STATE_ONLY", starpulse_contracts::STATE_ONLY.to_vec())?;
    module.add("RUN_TRAIL", starpulse_contracts::RUN_TRAIL.to_vec())?;
    module.add_function(wrap_pyfunction!(preference_faults, module)?)?;
    Ok(())
}
