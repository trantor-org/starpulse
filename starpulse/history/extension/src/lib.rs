//! History's write rules for Python. The caller's `store` runs each statement on its own connection, inside its
//! transaction, so this module opens no store. Documents cross as JSON text.

use std::cell::RefCell;
use std::rc::Rc;

use pyo3::call::PyCallArgs;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyTuple;
use serde_json::{Map, Value};
use starpulse_engine::Stop;
use starpulse_history::{Drawn, Read, Store};

/// Keep the first exception a call raised, and stop the write.
fn kept<T>(failed: &RefCell<Option<PyErr>>, result: PyResult<T>) -> Result<T, Stop> {
    result.map_err(|error| {
        failed.borrow_mut().get_or_insert(error);
        Stop::Malformed("the caller's store raised".to_owned())
    })
}

/// The caller's store; the first exception one of its methods raises is kept and raised once the write ends.
struct Caller<'a, 'py> {
    store: &'a Bound<'py, PyAny>,
    failed: Rc<RefCell<Option<PyErr>>>,
}

impl<'a, 'py> Caller<'a, 'py> {
    fn new(store: &'a Bound<'py, PyAny>) -> Self {
        Self {
            store,
            failed: Rc::default(),
        }
    }

    fn call<T>(&self, name: &str, args: impl PyCallArgs<'py>) -> Result<T, Stop>
    where
        T: for<'b> FromPyObject<'b, 'py>,
    {
        let found = self.store.call_method1(name, args);
        self.kept(found.and_then(|found| found.extract().map_err(Into::into)))
    }

    fn kept<T>(&self, result: PyResult<T>) -> Result<T, Stop> {
        kept(&self.failed, result)
    }

    fn done<T>(self, written: Result<T, Stop>) -> PyResult<T> {
        if let Some(error) = self.failed.take() {
            return Err(error);
        }
        written.map_err(|stop| {
            PyValueError::new_err(match stop {
                Stop::Malformed(reason) => reason,
                Stop::Invalid(_) | Stop::Store(_) => "the write was refused".to_owned(),
            })
        })
    }

    fn bound(&self, params: &[Option<&str>]) -> Result<Bound<'py, PyTuple>, Stop> {
        self.kept(PyTuple::new(self.store.py(), params))
    }
}

/// A machine the caller draws: its `initial` state and its `target(state, event)`.
struct Table {
    machine: Py<PyAny>,
    initial: String,
    failed: Rc<RefCell<Option<PyErr>>>,
}

impl Drawn for Table {
    fn initial(&self) -> &str {
        &self.initial
    }

    fn target(&self, current: Option<&str>, event: &str) -> Result<Option<String>, Stop> {
        let target = Python::attach(|py| {
            let current = current.unwrap_or(&self.initial);
            let target = self.machine.call_method1(py, "target", (current, event));
            target.and_then(|target| target.extract(py))
        });
        kept(&self.failed, target)
    }
}

impl Store for Caller<'_, '_> {
    fn rows(&self, sql: &str, params: &[Option<&str>]) -> Result<Vec<Read>, Stop> {
        self.call("rows", (sql, self.bound(params)?))
    }

    fn execute(&self, sql: &str, params: &[Option<&str>]) -> Result<usize, Stop> {
        self.call("execute", (sql, self.bound(params)?))
    }

    fn machine_id(&self, name: &str) -> Result<String, Stop> {
        self.call("machine_id", (name,))
    }

    fn declare(&self, machine: &str, state: &str) -> Result<(), Stop> {
        self.call::<Py<PyAny>>("declare", (machine, state))?;
        Ok(())
    }

    fn queue(&self, stream: &str, event_id: &str, fields: &Value) -> Result<(), Stop> {
        self.call::<Py<PyAny>>("queue", (stream, event_id, fields.to_string()))?;
        Ok(())
    }

    fn drawn(&mut self, name: &str) -> Result<Option<Rc<dyn Drawn>>, Stop> {
        let Some(table) = self.call::<Option<Py<PyAny>>>("drawn", (name,))? else {
            return Ok(None);
        };
        let initial = table
            .getattr(self.store.py(), "initial")
            .and_then(|initial| initial.extract(self.store.py()));
        let initial = self.kept(initial)?;
        let failed = Rc::clone(&self.failed);
        Ok(Some(Rc::new(Table {
            machine: table,
            initial,
            failed,
        })))
    }

    fn warn(&self, message: &str) {
        // a warning that fails is kept like any other call's and raised once the write ends
        let _ = self.call::<Py<PyAny>>("warn", (message,));
    }
}

fn object(text: &str) -> PyResult<Map<String, Value>> {
    serde_json::from_str(text).map_err(|error| PyValueError::new_err(error.to_string()))
}

/// `starpulse_history::record`.
#[pyfunction]
#[expect(
    clippy::needless_pass_by_value,
    reason = "pyo3 extracts an owned argument"
)]
fn record(
    store: &Bound<'_, PyAny>,
    event_id: &str,
    fields: &str,
    edge: Option<(String, String)>,
) -> PyResult<()> {
    let fields = object(fields)?;
    let mut caller = Caller::new(store);
    let written = starpulse_history::record(&mut caller, event_id, &fields, edge.as_ref());
    caller.done(written)
}

/// `starpulse_history::lane`.
#[pyfunction]
fn lane(
    store: &Bound<'_, PyAny>,
    event_id: &str,
    task: &str,
    status: &str,
    at: f64,
    actor: Option<&str>,
    entry: Option<&str>,
) -> PyResult<bool> {
    let entry = entry.map(object).transpose()?;
    let caller = Caller::new(store);
    let written =
        starpulse_history::lane(&caller, event_id, task, status, at, actor, entry.as_ref());
    caller.done(written)
}

/// `starpulse_history::add_lane`.
#[pyfunction]
fn add_lane(
    store: &Bound<'_, PyAny>,
    event_id: &str,
    task: &str,
    status: &str,
    at: f64,
    actor: Option<&str>,
) -> PyResult<bool> {
    let caller = Caller::new(store);
    let written = starpulse_history::add_lane(&caller, event_id, task, status, at, actor);
    caller.done(written)
}

/// The module's name is the interface's, `_starpulse_history.pyi`.
#[pymodule(name = "_starpulse_history")]
fn history_extension(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_function(wrap_pyfunction!(record, module)?)?;
    module.add_function(wrap_pyfunction!(lane, module)?)?;
    module.add_function(wrap_pyfunction!(add_lane, module)?)
}
