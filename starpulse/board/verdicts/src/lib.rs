//! The Board's write rules for Python's lane verdicts and its own saves. Documents cross as JSON text, the form the
//! writer is sent. What a verdict reads beyond them is asked of the caller's `board`, and a save runs on the caller's
//! connection: this module opens no store.

mod store;

use std::cell::RefCell;
use std::collections::HashMap;

use pyo3::call::PyCallArgs;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use serde::Serialize;
use serde::de::DeserializeOwned;
use serde_json::{Map, Value};
use starpulse_board::activation::{self, ActivateMachine, RetireMachine};
use starpulse_board::actor_history::{CloseRuns, DiscardRun, KeepFailedRun, OpenRun};
use starpulse_board::check_results::KeepCheckResults;
use starpulse_board::create::CreateTasks;
use starpulse_board::docs::PutDocs;
use starpulse_board::edit::EditTask;
use starpulse_board::event_log::FilingLog;
use starpulse_board::guard::{self, Config, Task};
use starpulse_board::milestones::{self, CreateMilestone, UpdateMilestone};
use starpulse_board::pattern::{self, Reuse};
use starpulse_board::policies::PutPolicy;
use starpulse_board::policy_writes::WritePolicy;
use starpulse_board::roles::PutRoles;
use starpulse_board::rules::Board;
use starpulse_board::task_lists::{PutTaskKinds, PutTaskTypes};
use starpulse_board::workspaces::{EndWorkspace, KeepWorkspace};
use starpulse_board::{criteria, entry, links, listed, sections};
use starpulse_board::{overlaps, policy_checks};
use starpulse_engine::{Stop, Store};

use crate::store::{Caller, carried, stopped};

fn parsed<T: DeserializeOwned>(text: &str) -> PyResult<T> {
    serde_json::from_str(text).map_err(|error| PyValueError::new_err(error.to_string()))
}

fn spelled(value: &impl Serialize) -> PyResult<String> {
    serde_json::to_string(value).map_err(|error| PyValueError::new_err(error.to_string()))
}

/// The caller's reads; the first one that raises is kept and raised once the judgement ends.
struct Reads<'a, 'py> {
    board: &'a Bound<'py, PyAny>,
    config: &'a Config,
    failed: RefCell<Option<PyErr>>,
}

impl<'py> Reads<'_, 'py> {
    fn read<T>(&self, name: &str, args: impl PyCallArgs<'py>) -> T
    where
        T: Default + for<'a> FromPyObject<'a, 'py>,
    {
        let found = self.board.call_method1(name, args);
        self.kept(found.and_then(|found| found.extract().map_err(Into::into)))
    }

    fn kept<T: Default>(&self, read: PyResult<T>) -> T {
        read.unwrap_or_else(|error| {
            self.failed.borrow_mut().get_or_insert(error);
            T::default()
        })
    }

    fn done<T>(self, judged: Result<T, String>) -> PyResult<T> {
        match self.failed.into_inner() {
            Some(error) => Err(error),
            None => judged.map_err(PyValueError::new_err),
        }
    }
}

impl Board for Reads<'_, '_> {
    fn state_of(&self, task: &str) -> Option<String> {
        self.read("state_of", (task,))
    }

    fn key_of(&self, name: &str) -> String {
        self.config.key_of(name)
    }

    fn archived(&self, task: &str) -> bool {
        self.read("archived", (task,))
    }

    fn holders(&self, field: &str, value: &str) -> Vec<String> {
        self.read("holders", (field, value))
    }

    fn kind_of(&self, task: &str) -> Option<String> {
        self.read("kind_of", (task,))
    }

    fn dependencies_of(&self, ids: &[String]) -> HashMap<String, Vec<String>> {
        self.read("dependencies_of", (ids.to_vec(),))
    }

    fn matrix(&self) -> &Value {
        &self.config.matrix
    }

    fn linked(&self, uuid: &str) -> Vec<(String, String, i64)> {
        self.read("linked", (uuid,))
    }

    fn pull_of(&self, repo: &str, number: i64) -> Option<Value> {
        let found: Option<String> = self.read("pull_of", (repo, number));
        found.and_then(|text| self.kept(parsed(&text).map(Some)))
    }

    fn result_of(&self, uuid: &str, repo: &str, number: i64, name: &str) -> Option<String> {
        self.read("result_of", (uuid, repo, number, name))
    }

    fn listed(&self, field: &str) -> Vec<String> {
        self.read("listed", (field,))
    }

    fn trail_of(&self, machine: &str, task: &str) -> Vec<Value> {
        let found: String = self.read("trail_of", (machine, task));
        if found.is_empty() {
            return Vec::new();
        }
        self.kept(parsed(&found))
    }
}

fn task(front: &str, body: &str) -> PyResult<Task> {
    Ok(Task {
        front: parsed(front)?,
        body: body.to_owned(),
    })
}

/// A policy's write rules, compiled from its bindings.
#[pyclass(frozen, module = "_starpulse_board")]
struct Rules(guard::Rules);

#[pymethods]
impl Rules {
    #[new]
    fn new(bindings: &str) -> PyResult<Self> {
        guard::Rules::load(&parsed::<Vec<Value>>(bindings)?)
            .map(Self)
            .map_err(PyValueError::new_err)
    }

    /// Whether a policy holds the task of `record` from done until its work merges.
    fn awaits_merge(&self, record: &str) -> PyResult<bool> {
        Ok(self.0.awaits_merge(&parsed(record)?))
    }

    /// The verdict on the write of `front` over `earlier` (none for a create) by `actor`, as JSON.
    #[expect(clippy::too_many_arguments, reason = "the parts of one write")]
    fn judge(
        &self,
        config: &str,
        board: &Bound<'_, PyAny>,
        earlier: Option<(&str, &str)>,
        front: &str,
        body: &str,
        typed: &str,
        actor: &str,
    ) -> PyResult<String> {
        let config: Config = parsed(config)?;
        let earlier = earlier.map(|(front, body)| task(front, body)).transpose()?;
        let reads = Reads {
            board,
            config: &config,
            failed: RefCell::new(None),
        };
        let judged = self.0.judge(
            &config,
            &reads,
            earlier.as_ref(),
            task(front, body)?,
            &parsed(typed)?,
            actor,
        );
        let (verdict, _) = reads.done(judged)?;
        spelled(&verdict)
    }

    /// For each of `lanes`, the move update of the rule that refuses moving the task there, null when none does, as one
    /// JSON object; the task and `config` are parsed once for them all, and a text check they share runs once.
    #[expect(clippy::needless_pass_by_value, reason = "Python hands over a list")]
    fn standings(
        &self,
        config: &str,
        board: &Bound<'_, PyAny>,
        front: &str,
        body: &str,
        lanes: Vec<String>,
    ) -> PyResult<String> {
        let config: Config = parsed(config)?;
        let reads = Reads {
            board,
            config: &config,
            failed: RefCell::new(None),
        };
        let task = task(front, body)?;
        let _reuse = Reuse::start();
        let found = self.0.standings(&config, &reads, &task, &lanes);
        spelled(&reads.done(found)?)
    }
}

/// How many text checks this thread's judgements have run on the pattern engine, for a test that they repeat none.
#[pyfunction]
fn text_searches() -> u64 {
    pattern::text_searches()
}

/// `front` once the effects of the lane it enters from `earlier` have filled it.
#[pyfunction]
#[pyo3(signature = (config, front, earlier, criteria))]
fn entered(
    config: &str,
    front: &str,
    earlier: Option<&str>,
    criteria: Option<Vec<String>>,
) -> PyResult<String> {
    let config: Config = parsed(config)?;
    let earlier: Option<Map<String, Value>> = earlier.map(parsed).transpose()?;
    let criteria: Option<Vec<Value>> =
        criteria.map(|texts| texts.into_iter().map(Value::from).collect());
    spelled(&config.entered(&parsed(front)?, earlier.as_ref(), criteria.as_deref()))
}

/// The edit of `write` (the writer's `edit_task` record) made on the `record` and `held` state of a task its caller
/// read, as JSON: what it appends and what the rules judge.
#[pyfunction]
fn made_edit(write: &str, record: &str, held: &str) -> PyResult<String> {
    let write: EditTask = parsed(write)?;
    let made = write.preview(&parsed(record)?, parsed(held)?);
    spelled(&made.map_err(PyValueError::new_err)?)
}

/// The event code of a create made in this process: the caller's `lane`, which writes on the connection the create
/// runs on.
struct Told<'a, 'py> {
    lane: &'a Bound<'py, PyAny>,
}

impl<'py> FilingLog<Caller<'_, 'py>> for Told<'_, 'py> {
    fn lane(
        &mut self,
        _db: &Caller<'_, 'py>,
        (event_id, task, status): (&str, &str, &str),
        at: f64,
        actor: &str,
        entry: Option<&Map<String, Value>>,
    ) -> Result<(), Stop> {
        let entry = entry.map(|entry| Value::Object(entry.clone()).to_string());
        self.lane
            .call1((event_id, task, status, at, actor, entry))
            .map_err(carried)?;
        Ok(())
    }
}

/// The park of the `EditTask` `write`, planned over the `record` and `held` state its caller read and the store it reads
/// the rest of on `connection`, as JSON; `{refused, ...}` for one the task does not take.
#[pyfunction]
fn park_plan(
    connection: &Bound<'_, PyAny>,
    write: &str,
    record: &str,
    held: &str,
) -> PyResult<String> {
    let write: EditTask = parsed(write)?;
    let planned = write.plan(&Caller(connection), &parsed(record)?, parsed(held)?);
    spelled(&planned.map_err(stopped)?)
}

/// The reopen of the `EditTask` `write`, planned over the `held` state its caller read and the store it reads the rest
/// of on `connection`, as JSON; `{refused, ...}` for one the task does not take.
#[pyfunction]
fn reopen_plan(connection: &Bound<'_, PyAny>, write: &str, held: &str) -> PyResult<String> {
    let write: EditTask = parsed(write)?;
    let planned = write.plan_reopen(&Caller(connection), parsed(held)?);
    spelled(&planned.map_err(stopped)?)
}

/// The move of the writer's `edit_task` record `write`, planned over the task's `record` and `held` state, as JSON.
#[pyfunction]
fn move_plan(write: &str, record: &str, held: &str) -> PyResult<String> {
    let write: EditTask = parsed(write)?;
    let planned = write.plan_move(&parsed(record)?, parsed(held)?);
    spelled(&planned.map_err(PyValueError::new_err)?)
}

/// The writer's `create_tasks` record `write` filed on the caller's `connection`, inside its transaction, under its
/// board's `rules`: the answer of each task, as JSON.
#[pyfunction]
fn create_tasks(
    connection: &Bound<'_, PyAny>,
    rules: &Bound<'_, Rules>,
    write: &str,
    lane: &Bound<'_, PyAny>,
) -> PyResult<String> {
    let write: CreateTasks = parsed(write)?;
    let mut log = Told { lane };
    let filed = write.file(&Caller(connection), &mut log, &rules.get().0, None);
    spelled(&filed.map_err(stopped)?)
}

#[pyfunction]
fn default_cell(task: &str, matrix: &str, render_approval: &str) -> PyResult<String> {
    let (task, matrix) = (parsed(task)?, parsed(matrix)?);
    spelled(&entry::default_cell(&task, &matrix, render_approval))
}

#[pyfunction]
fn frozen_refusal(earlier: Option<&str>, front: &str, actor: &str) -> PyResult<Option<String>> {
    let earlier = earlier.map(|front| task(front, "")).transpose()?;
    Ok(guard::frozen_refusal(
        earlier.as_ref(),
        &parsed(front)?,
        actor,
    ))
}

#[pyfunction]
fn freeze_refusal(task: &str, assignee: &str, who: &str) -> Option<String> {
    guard::freeze_refusal(task, assignee, who)
}

#[pyfunction]
fn unfreeze_refusal(task: &str, by: &str, who: &str, started: bool, gone: bool) -> Option<String> {
    guard::unfreeze_refusal(task, by, who, started, gone)
}

#[pyfunction]
#[pyo3(signature = (held, entries, ask, now))]
fn written(held: &str, entries: Option<&str>, ask: Option<&str>, now: f64) -> PyResult<String> {
    let held: Vec<Value> = parsed(held)?;
    let entries: Option<Vec<Value>> = entries.map(parsed).transpose()?;
    let ask: Option<Value> = ask.map(parsed).transpose()?;
    let stored = criteria::written(&held, entries.as_deref(), ask.as_ref(), now)
        .map_err(PyValueError::new_err)?;
    spelled(&stored)
}

#[pyfunction]
#[expect(
    clippy::needless_pass_by_value,
    reason = "PyO3 hands the list over by value"
)]
fn stop_entries(conditions: Vec<String>) -> PyResult<String> {
    spelled(&criteria::stop_entries(&conditions))
}

#[pyfunction]
fn cleared_stops(entries: &str) -> PyResult<String> {
    spelled(&criteria::cleared_stops(&parsed::<Vec<Value>>(entries)?))
}

#[pyfunction]
fn withdrawn(entries: &str) -> PyResult<String> {
    spelled(&criteria::withdrawn(&parsed::<Vec<Value>>(entries)?))
}

#[pyfunction]
fn meet_answer(held: &str, answer: &str) -> PyResult<String> {
    // no request makes this call, so no harness wrote it
    let met = criteria::meet_answer(&parsed::<Vec<Value>>(held)?, &parsed(answer)?, "")
        .map_err(PyValueError::new_err)?;
    spelled(&met)
}

#[pyfunction]
fn section_items(body: &str, name: &str) -> Vec<String> {
    sections::section_items(body, name)
}

/// What `write` makes of `record` on the caller's `connection`, as JSON.
fn saved<T: DeserializeOwned>(
    connection: &Bound<'_, PyAny>,
    record: &str,
    write: impl FnOnce(&T, &dyn Store) -> Result<Value, Stop>,
) -> PyResult<String> {
    let made = write(&parsed(record)?, &Caller(connection)).map_err(stopped)?;
    spelled(&made)
}

/// `starpulse_board::milestones::next_key`.
#[pyfunction]
fn next_milestone(connection: &Bound<'_, PyAny>) -> PyResult<String> {
    milestones::next_key(&Caller(connection)).map_err(stopped)
}

/// `starpulse_board::listed::body`.
#[pyfunction]
fn listed_body(connection: &Bound<'_, PyAny>, document: &str) -> PyResult<String> {
    listed::body(&Caller(connection), document).map_err(stopped)
}

/// `starpulse_board::listed::restate` of the task `task`, by UUID, for an edit this process appended itself.
#[pyfunction]
fn restate_listed(connection: &Bound<'_, PyAny>, task: &str, by: &str) -> PyResult<()> {
    listed::restate(&Caller(connection), listed::Parent::Task(task), by).map_err(stopped)
}

/// `CreateMilestone::insert` of the writer's `create_milestone` record under `key`.
#[pyfunction]
fn create_milestone(connection: &Bound<'_, PyAny>, record: &str, key: &str) -> PyResult<()> {
    let write: CreateMilestone = parsed(record)?;
    write.insert(&Caller(connection), key).map_err(stopped)
}

/// `UpdateMilestone::apply`.
#[pyfunction]
fn update_milestone(connection: &Bound<'_, PyAny>, record: &str) -> PyResult<String> {
    saved(connection, record, UpdateMilestone::apply)
}

/// `PutDocs::apply`.
#[pyfunction]
fn put_docs(connection: &Bound<'_, PyAny>, record: &str) -> PyResult<String> {
    saved(connection, record, PutDocs::apply)
}

/// `PutPolicy::apply`.
#[pyfunction]
fn put_policy(connection: &Bound<'_, PyAny>, record: &str) -> PyResult<String> {
    saved(connection, record, PutPolicy::apply)
}

/// `WritePolicy::apply`.
#[pyfunction]
fn write_policy(connection: &Bound<'_, PyAny>, record: &str) -> PyResult<String> {
    saved(connection, record, WritePolicy::apply)
}

/// The pairs of rules of `policies` that could move one task at once on the `board` machine's document, as JSON.
#[pyfunction]
fn policy_overlaps(policies: &str, board: &str, one_record: Vec<String>) -> PyResult<String> {
    let policies = parsed::<Vec<Value>>(policies)?;
    let board = parsed::<Value>(board)?;
    let found = overlaps::overlaps(
        &policies.iter().collect::<Vec<_>>(),
        (!board.is_null()).then_some(&board),
        &one_record.into_iter().collect(),
        None,
    );
    spelled(&found)
}

/// The values of the task field `field` that the policy binding `binding` names by text.
#[pyfunction]
fn policy_named(binding: &str, field: &str) -> PyResult<Vec<String>> {
    Ok(policy_checks::named(&parsed(binding)?, field)
        .into_iter()
        .collect())
}

/// `OpenRun::apply`.
#[pyfunction]
fn open_run(connection: &Bound<'_, PyAny>, record: &str) -> PyResult<String> {
    saved(connection, record, OpenRun::apply)
}

/// `CloseRuns::apply`.
#[pyfunction]
fn close_runs(connection: &Bound<'_, PyAny>, record: &str) -> PyResult<String> {
    saved(connection, record, CloseRuns::apply)
}

/// `DiscardRun::apply`.
#[pyfunction]
fn discard_run(connection: &Bound<'_, PyAny>, record: &str) -> PyResult<String> {
    saved(connection, record, DiscardRun::apply)
}

/// `KeepFailedRun::apply`.
#[pyfunction]
fn keep_failed_run(connection: &Bound<'_, PyAny>, record: &str) -> PyResult<String> {
    saved(connection, record, KeepFailedRun::apply)
}

/// `KeepCheckResults::apply`.
#[pyfunction]
fn keep_check_results(connection: &Bound<'_, PyAny>, record: &str) -> PyResult<String> {
    saved(connection, record, KeepCheckResults::apply)
}

/// `KeepWorkspace::apply`.
#[pyfunction]
fn keep_workspace(connection: &Bound<'_, PyAny>, record: &str) -> PyResult<String> {
    saved(connection, record, KeepWorkspace::apply)
}

/// `EndWorkspace::apply`.
#[pyfunction]
fn end_workspace(connection: &Bound<'_, PyAny>, record: &str) -> PyResult<String> {
    saved(connection, record, EndWorkspace::apply)
}

/// `PutRoles::apply`.
#[pyfunction]
fn put_roles(connection: &Bound<'_, PyAny>, record: &str) -> PyResult<String> {
    let write: PutRoles = parsed(record)?;
    spelled(&write.apply(&Caller(connection)).map_err(refused)?)
}

/// `starpulse_board::links::put` of the writer's `put_task_link` record.
#[pyfunction]
fn put_link(connection: &Bound<'_, PyAny>, record: &str) -> PyResult<String> {
    saved(connection, record, |link, db| links::put(db, link))
}

/// `starpulse_board::links::remove`.
#[pyfunction]
fn remove_link(connection: &Bound<'_, PyAny>, record: &str) -> PyResult<String> {
    saved(connection, record, |link, db| links::remove(db, link))
}

pyo3::create_exception!(_starpulse_board, Refused, PyValueError);

/// The exception of a machine write that stopped: a refusal is `Refused(code, error)`, for the caller to raise as its own.
fn refused(stop: Stop) -> PyErr {
    match stop {
        Stop::Invalid(invalid) => Refused::new_err((invalid.code, invalid.error)),
        other => stopped(other),
    }
}

/// `ActivateMachine::apply` of the writer's `activate_machine` record.
#[pyfunction]
fn activate_machine(connection: &Bound<'_, PyAny>, record: &str) -> PyResult<String> {
    let write: ActivateMachine = parsed(record)?;
    spelled(&write.apply(&Caller(connection)).map_err(refused)?)
}

/// `RetireMachine::apply`.
#[pyfunction]
fn retire_machine(connection: &Bound<'_, PyAny>, record: &str) -> PyResult<String> {
    let write: RetireMachine = parsed(record)?;
    spelled(&write.apply(&Caller(connection)).map_err(refused)?)
}

/// `starpulse_board::activation::stranded` of the board definition `document`, its states' ids apart.
#[pyfunction]
fn check_stranded(connection: &Bound<'_, PyAny>, document: &str) -> PyResult<()> {
    activation::stranded(&Caller(connection), &parsed(document)?).map_err(refused)
}

/// `PutTaskKinds::apply` of the writer's `put_task_kinds` record.
#[pyfunction]
fn put_task_kinds(connection: &Bound<'_, PyAny>, record: &str) -> PyResult<String> {
    let write: PutTaskKinds = parsed(record)?;
    spelled(&write.apply(&Caller(connection)).map_err(refused)?)
}

/// `PutTaskTypes::apply` of the writer's `put_task_types` record.
#[pyfunction]
fn put_task_types(connection: &Bound<'_, PyAny>, record: &str) -> PyResult<String> {
    let write: PutTaskTypes = parsed(record)?;
    spelled(&write.apply(&Caller(connection)).map_err(refused)?)
}

/// The module's name is the interface's, `_starpulse_board.pyi`.
#[pymodule(name = "_starpulse_board")]
fn board_verdicts(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_class::<Rules>()?;
    module.add("Refused", module.py().get_type::<Refused>())?;
    for function in [
        wrap_pyfunction!(entered, module)?,
        wrap_pyfunction!(text_searches, module)?,
        wrap_pyfunction!(made_edit, module)?,
        wrap_pyfunction!(park_plan, module)?,
        wrap_pyfunction!(move_plan, module)?,
        wrap_pyfunction!(reopen_plan, module)?,
        wrap_pyfunction!(create_tasks, module)?,
        wrap_pyfunction!(default_cell, module)?,
        wrap_pyfunction!(frozen_refusal, module)?,
        wrap_pyfunction!(freeze_refusal, module)?,
        wrap_pyfunction!(unfreeze_refusal, module)?,
        wrap_pyfunction!(written, module)?,
        wrap_pyfunction!(stop_entries, module)?,
        wrap_pyfunction!(cleared_stops, module)?,
        wrap_pyfunction!(withdrawn, module)?,
        wrap_pyfunction!(meet_answer, module)?,
        wrap_pyfunction!(section_items, module)?,
        wrap_pyfunction!(listed_body, module)?,
        wrap_pyfunction!(restate_listed, module)?,
        wrap_pyfunction!(next_milestone, module)?,
        wrap_pyfunction!(create_milestone, module)?,
        wrap_pyfunction!(update_milestone, module)?,
        wrap_pyfunction!(put_docs, module)?,
        wrap_pyfunction!(open_run, module)?,
        wrap_pyfunction!(close_runs, module)?,
        wrap_pyfunction!(discard_run, module)?,
        wrap_pyfunction!(keep_failed_run, module)?,
        wrap_pyfunction!(keep_check_results, module)?,
        wrap_pyfunction!(keep_workspace, module)?,
        wrap_pyfunction!(end_workspace, module)?,
        wrap_pyfunction!(put_policy, module)?,
        wrap_pyfunction!(write_policy, module)?,
        wrap_pyfunction!(policy_overlaps, module)?,
        wrap_pyfunction!(policy_named, module)?,
        wrap_pyfunction!(put_roles, module)?,
        wrap_pyfunction!(put_task_kinds, module)?,
        wrap_pyfunction!(put_task_types, module)?,
        wrap_pyfunction!(put_link, module)?,
        wrap_pyfunction!(remove_link, module)?,
        wrap_pyfunction!(activate_machine, module)?,
        wrap_pyfunction!(retire_machine, module)?,
        wrap_pyfunction!(check_stranded, module)?,
    ] {
        module.add_function(function)?;
    }
    Ok(())
}
