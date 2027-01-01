//! The Sessions write rules for Python. Each statement runs on the caller's `SQLAlchemy` connection, so this module
//! opens no store. Documents cross as JSON text, the form the writer is sent. `stats` looks at many of a session
//! read's files without the interpreter lock.

use std::path::{Path, PathBuf};
use std::time::UNIX_EPOCH;

use pyo3::IntoPyObjectExt;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyTuple;
use serde::de::DeserializeOwned;
use starpulse_engine::Stop;
use starpulse_sessions::{Store, Value};

/// Why a write was not made: what the caller's connection raised, or what the rules could not do.
enum Failed {
    Raised(PyErr),
    Stopped(Stop),
}

impl From<PyErr> for Failed {
    fn from(error: PyErr) -> Self {
        Self::Raised(error)
    }
}

impl From<Stop> for Failed {
    fn from(stop: Stop) -> Self {
        Self::Stopped(stop)
    }
}

impl From<Failed> for PyErr {
    fn from(failed: Failed) -> Self {
        match failed {
            Failed::Raised(error) => error,
            Failed::Stopped(Stop::Malformed(reason)) => PyValueError::new_err(reason),
            Failed::Stopped(Stop::Invalid(_) | Stop::Store(_)) => {
                PyValueError::new_err("the write was refused")
            }
        }
    }
}

struct Caller<'a, 'py>(&'a Bound<'py, PyAny>);

impl<'py> Caller<'_, 'py> {
    fn result(&self, sql: &str, params: &[Value]) -> PyResult<Bound<'py, PyAny>> {
        let py = self.0.py();
        let bound = params
            .iter()
            .map(|value| match value {
                Value::Null => Ok(py.None().into_bound(py)),
                Value::Integer(number) => number.into_bound_py_any(py),
                Value::Real(number) => number.into_bound_py_any(py),
                Value::Text(text) => text.into_bound_py_any(py),
                Value::Blob(bytes) => bytes.into_bound_py_any(py),
            })
            .collect::<PyResult<Vec<_>>>()?;
        self.0
            .call_method1("exec_driver_sql", (sql, PyTuple::new(py, bound)?))
    }
}

impl Store for Caller<'_, '_> {
    type Error = Failed;

    fn run(&self, sql: &str, params: &[Value]) -> Result<usize, Failed> {
        let changed = self.result(sql, params)?.getattr("rowcount")?;
        Ok(changed.extract()?)
    }

    fn text(&self, sql: &str, params: &[Value]) -> Result<Option<String>, Failed> {
        let found = self.result(sql, params)?.call_method0("scalar")?;
        Ok(found.extract()?)
    }
}

fn parsed<T: DeserializeOwned>(text: &str) -> PyResult<T> {
    serde_json::from_str(text).map_err(|error| PyValueError::new_err(error.to_string()))
}

/// `starpulse_sessions::bind`.
#[pyfunction]
fn bind(connection: &Bound<'_, PyAny>, record: &str) -> PyResult<()> {
    Ok(starpulse_sessions::bind(
        &Caller(connection),
        &parsed(record)?,
    )?)
}

/// `starpulse_sessions::change`.
#[pyfunction]
fn change(connection: &Bound<'_, PyAny>, record: &str) -> PyResult<Option<String>> {
    Ok(starpulse_sessions::change(
        &Caller(connection),
        &parsed(record)?,
    )?)
}

/// `starpulse_sessions::same_model`.
#[pyfunction]
fn same_model(one: &str, other: &str) -> bool {
    starpulse_sessions::same_model(one, other)
}

/// `starpulse_sessions::add`.
#[pyfunction]
fn add(connection: &Bound<'_, PyAny>, record: &str) -> PyResult<()> {
    Ok(starpulse_sessions::add(
        &Caller(connection),
        &parsed(record)?,
    )?)
}

/// `starpulse_sessions::mark`.
#[pyfunction]
fn mark(connection: &Bound<'_, PyAny>, record: &str) -> PyResult<()> {
    Ok(starpulse_sessions::mark(
        &Caller(connection),
        &parsed(record)?,
    )?)
}

fn version(path: &Path) -> Option<(u64, u64)> {
    let found = std::fs::metadata(path).ok()?;
    let written = found.modified().ok()?.duration_since(UNIX_EPOCH).ok()?;
    Some((u64::try_from(written.as_nanos()).ok()?, found.len()))
}

/// The `(st_mtime_ns, st_size)` of each of `paths`, None for one that cannot be read. The interpreter lock is given up
/// once for them all: a `stat` from Python gives it up and waits for it again for each path.
#[pyfunction]
#[expect(
    clippy::needless_pass_by_value,
    reason = "pyo3 extracts an owned argument"
)]
fn stats(py: Python<'_>, paths: Vec<PathBuf>) -> Vec<Option<(u64, u64)>> {
    py.detach(|| paths.iter().map(|path| version(path)).collect())
}

/// The module's name is the interface's, `_starpulse_sessions.pyi`.
#[pymodule(name = "_starpulse_sessions")]
fn sessions_verdicts(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_function(wrap_pyfunction!(bind, module)?)?;
    module.add_function(wrap_pyfunction!(change, module)?)?;
    module.add_function(wrap_pyfunction!(mark, module)?)?;
    module.add_function(wrap_pyfunction!(add, module)?)?;
    module.add_function(wrap_pyfunction!(same_model, module)?)?;
    module.add_function(wrap_pyfunction!(stats, module)?)
}
