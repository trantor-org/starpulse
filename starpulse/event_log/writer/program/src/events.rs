//! An appended event's outbox row, its history, and its place on its task's `machine_tasks` row and card, which
//! `starpulse_events` judges.

use std::rc::Rc;

use rusqlite::{OptionalExtension, Transaction};
use serde_json::{Map, Value, json};
use starpulse_board::event_log::EventLog;
use starpulse_events::{Caller, Drawn};

pub(crate) use starpulse_engine::{declare_state, machine_id, outbox::queue};

use crate::history;
use crate::machines::{self, Machines};
use crate::writes::Stop;

const STREAM: &str = "machine:events";

/// Queue the event and, when it is new, keep its history and place it: `[cursor, new]`. A history or placement that
/// fails keeps none of its own rows and leaves the event queued, as the Python append does.
pub(crate) fn append(
    transaction: &Transaction,
    machines: &mut Machines,
    stream: &str,
    event_id: &str,
    fields: &Map<String, Value>,
    task_keys: Option<&str>,
    edge: Option<&(String, String)>,
) -> Result<Value, Stop> {
    let new = queue(transaction, stream, event_id, fields)?;
    if new && stream == STREAM {
        kept(transaction, "followed", event_id, |transaction| {
            history::record(transaction, machines, event_id, fields, edge)?;
            kept(transaction, "placed", event_id, |transaction| {
                let mut known = Known {
                    transaction,
                    machines,
                    task_keys,
                };
                starpulse_events::place(transaction, &mut known, event_id, fields).map(drop)
            })
        })?;
    }
    let cursor: Option<i64> = transaction
        .prepare_cached("SELECT seq FROM event_outbox WHERE event_id = ?1")?
        .query_row([event_id], |row| row.get(0))
        .optional()?;
    Ok(json!([cursor, new]))
}

/// The event code a Board write is handed, placing on the machines the writer draws.
pub(crate) struct Placing<'a>(pub(crate) &'a mut Machines);

impl EventLog for Placing<'_> {
    fn restate_phase(&mut self, transaction: &Transaction, key: &str) -> Result<(), Stop> {
        restate_phase(transaction, self.0, key)
    }

    fn lane(
        &mut self,
        transaction: &Transaction,
        (event_id, task, status): (&str, &str, &str),
        at: f64,
        actor: &str,
        entry: Option<&Map<String, Value>>,
    ) -> Result<(), Stop> {
        history::lane(transaction, event_id, task, status, at, Some(actor), entry)?;
        Ok(())
    }

    fn append(
        &mut self,
        transaction: &Transaction,
        event_id: &str,
        fields: &Map<String, Value>,
        edge: Option<&(String, String)>,
    ) -> Result<bool, Stop> {
        let appended = append(transaction, self.0, STREAM, event_id, fields, None, edge)?;
        Ok(appended[1] == json!(true))
    }
}

/// Make `write` in the savepoint `name`: one that stops keeps nothing and is logged. A store error while placing is
/// returned instead, so the history around it is dropped too, as is one for which `SQLite` ended the transaction.
fn kept(
    transaction: &Transaction,
    name: &str,
    event_id: &str,
    write: impl FnOnce(&Transaction) -> Result<(), Stop>,
) -> Result<(), Stop> {
    transaction.execute_batch(&format!("SAVEPOINT {name}"))?;
    if let Err(stop) = write(transaction) {
        let reason = match stop {
            // SQLite ended the whole transaction, the event with it
            Stop::Store(error) if transaction.is_autocommit() => return Err(error.into()),
            Stop::Store(error) if name == "placed" => return Err(error.into()),
            Stop::Store(error) => error.to_string(),
            Stop::Malformed(reason) => reason,
            Stop::Invalid(_) => "its rules refuse it".to_owned(),
        };
        eprintln!("starpulse-writer: {event_id} was appended and not {name}: {reason}");
        transaction.execute_batch(&format!("ROLLBACK TO {name}"))?;
    }
    transaction.execute_batch(&format!("RELEASE {name}"))?;
    Ok(())
}

/// What placing asks of the writer: the machines its store draws, and the task key scheme an append was sent with.
struct Known<'a, 't> {
    transaction: &'a Transaction<'t>,
    machines: &'a mut Machines,
    task_keys: Option<&'a str>,
}

/// A compiled machine as events are placed on it.
struct Table(Rc<machines::Drawn>);

impl Drawn for Table {
    fn target(&self, current: Option<&str>, event: &str) -> Result<Option<String>, Stop> {
        Ok(self.0.target(current, event).map(str::to_owned))
    }

    fn sourced(&self) -> bool {
        self.0.machine.source.is_some()
    }

    fn links(&self) -> Vec<(&str, &str)> {
        self.0
            .links
            .iter()
            .map(|link| (link.state.as_str(), link.machine.as_str()))
            .collect()
    }

    fn terminal(&self, state: &str) -> bool {
        self.0.machine.ends(state)
    }
}

/// The role key `working` is named by, as `StateRoles.meant`: NULL while no policy that is on names it.
const WORKING_ROLE: &str = concat!(
    "SELECT CASE WHEN count(r.key) = 0 THEN NULL ELSE max(CASE WHEN r.key = '",
    starpulse_contracts::role!(working),
    "' THEN r.value END) END FROM policies p JOIN policy_versions v \
    ON v.id = (SELECT w.id FROM policy_versions w WHERE w.hash = p.hash AND w.policy_id = p.id LIMIT 1), \
    json_each(v.document, '$.roles') r WHERE json_extract(v.document, '$.on')"
);

impl Caller for Known<'_, '_> {
    fn drawn(&mut self, name: &str) -> Result<Option<Rc<dyn Drawn>>, Stop> {
        let drawn = self.machines.drawn(self.transaction, name)?;
        Ok(drawn.map(|drawn| Rc::new(Table(drawn)) as Rc<dyn Drawn>))
    }

    fn working(&mut self) -> Result<Option<String>, Stop> {
        let board = self.machines.drawn(self.transaction, "board")?;
        let role: Option<String> = self
            .transaction
            .query_row(WORKING_ROLE, [], |row| row.get(0))?;
        Ok(board.and_then(|board| board.working(role.as_deref()?).map(str::to_owned)))
    }

    fn is_key(&mut self, task: &str) -> Result<bool, Stop> {
        self.machines.is_key(self.task_keys, task)
    }
}

/// Set the card of task `key` from the machine rows it holds; null off the working lane.
pub(crate) fn restate_phase(
    transaction: &Transaction,
    machines: &mut Machines,
    key: &str,
) -> Result<(), Stop> {
    let mut known = Known {
        transaction,
        machines,
        task_keys: None,
    };
    starpulse_events::restate_phase(transaction, &mut known, key)
}
