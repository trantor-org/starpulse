//! The Run History's fold for Python. Rows and entries cross as JSON text, and the caller reads and writes its own
//! store: this module opens none.

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use serde_json::Error;
use starpulse_runs::fold::{Entry, Row, Rows};

/// The run rows and the workflow rows, each with its key.
type Spelled = (Vec<([String; 3], Row)>, Vec<([String; 2], Row)>);

fn unreadable(error: &Error) -> PyErr {
    PyValueError::new_err(error.to_string())
}

/// A fold under way: the rows it holds, onto which each entry folds in order.
#[pyclass]
struct Folding(Rows);

#[pymethods]
impl Folding {
    #[new]
    fn new(rows: &str) -> PyResult<Self> {
        let (runs, workflows): Spelled =
            serde_json::from_str(rows).map_err(|error| unreadable(&error))?;
        Ok(Self(Rows {
            runs: runs.into_iter().collect(),
            workflows: workflows.into_iter().collect(),
        }))
    }

    fn apply(&mut self, entry: &str) -> PyResult<()> {
        let entry: Entry = serde_json::from_str(entry).map_err(|error| unreadable(&error))?;
        self.0.apply(&entry).map_err(PyValueError::new_err)
    }

    /// The rows the fold holds, which it gives up.
    fn take(&mut self) -> PyResult<String> {
        let rows = std::mem::take(&mut self.0);
        let spelled: Spelled = (
            rows.runs.into_iter().collect(),
            rows.workflows.into_iter().collect(),
        );
        serde_json::to_string(&spelled).map_err(|error| unreadable(&error))
    }
}

/// The module's name is the interface's, `_starpulse_runs.pyi`.
#[pymodule(name = "_starpulse_runs")]
fn runs_verdicts(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_class::<Folding>()
}
