//! The store a write rule runs on for Python: each statement runs on the caller's `SQLAlchemy` connection, so this module
//! opens none.

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyTuple;
use pyo3::{IntoPyObjectExt, PyResult};
use rusqlite::Error;
use starpulse_engine::{Row, Stop, Store, Value};

/// The caller's connection, inside its transaction.
pub(crate) struct Connection<'a, 'py>(pub(crate) &'a Bound<'py, PyAny>);

/// What Python raised, as a write rule carries it out to `raised`.
pub(crate) fn carried(error: PyErr) -> Error {
    Error::ToSqlConversionFailure(Box::new(error))
}

/// The exception of a rule's store error: what Python raised, itself.
fn raised(error: Error) -> PyErr {
    match error {
        Error::ToSqlConversionFailure(inner) => match inner.downcast::<PyErr>() {
            Ok(raised) => *raised,
            Err(other) => PyValueError::new_err(other.to_string()),
        },
        other => PyValueError::new_err(other.to_string()),
    }
}

/// The exception of a write that stopped.
pub(crate) fn stopped(stop: Stop) -> PyErr {
    match stop {
        Stop::Store(error) => raised(error),
        Stop::Malformed(reason) => PyValueError::new_err(reason),
        Stop::Invalid(invalid) => PyValueError::new_err(invalid.error),
    }
}

fn tuple<'py>(py: Python<'py>, params: &[Value]) -> PyResult<Bound<'py, PyTuple>> {
    let values = params
        .iter()
        .map(|value| match value {
            Value::Null => Ok(py.None().into_bound(py)),
            Value::Integer(number) => number.into_bound_py_any(py),
            Value::Real(number) => number.into_bound_py_any(py),
            Value::Text(text) => text.into_bound_py_any(py),
            Value::Blob(bytes) => bytes.into_bound_py_any(py),
        })
        .collect::<PyResult<Vec<_>>>()?;
    PyTuple::new(py, values)
}

fn read(value: &Bound<'_, PyAny>) -> PyResult<Value> {
    Ok(if value.is_none() {
        Value::Null
    } else if let Ok(number) = value.extract::<i64>() {
        Value::Integer(number)
    } else if let Ok(number) = value.extract::<f64>() {
        Value::Real(number)
    } else if let Ok(text) = value.extract::<String>() {
        Value::Text(text)
    } else {
        Value::Blob(value.extract()?)
    })
}

impl<'py> Connection<'_, 'py> {
    fn result(&self, sql: &str, params: &[Value]) -> rusqlite::Result<Bound<'py, PyAny>> {
        tuple(self.0.py(), params)
            .and_then(|params| self.0.call_method1("exec_driver_sql", (sql, params)))
            .map_err(carried)
    }
}

impl Store for Connection<'_, '_> {
    fn run(&self, sql: &str, params: &[Value]) -> rusqlite::Result<usize> {
        let changed = self.result(sql, params)?.getattr("rowcount");
        let changed: isize = changed
            .and_then(|changed| changed.extract())
            .map_err(carried)?;
        Ok(usize::try_from(changed).unwrap_or_default())
    }

    fn fetch(&self, sql: &str, params: &[Value]) -> rusqlite::Result<Vec<Row>> {
        let result = self.result(sql, params)?;
        let rows = || -> PyResult<Vec<Row>> {
            result
                .call_method0("fetchall")?
                .try_iter()?
                .map(|row| {
                    let values = row?.try_iter()?.map(|value| read(&value?));
                    Ok(Row(values.collect::<PyResult<_>>()?))
                })
                .collect()
        };
        rows().map_err(carried)
    }
}
