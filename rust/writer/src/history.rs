//! The writer's side of the History crate: its transaction runs the statements `starpulse_history` writes with.

use std::rc::Rc;

use rusqlite::{Transaction, params_from_iter};
use serde_json::{Map, Value};
use starpulse_history::{Drawn, Read, Store};

use crate::events;
use crate::machines::{self, Machines};
use crate::writes::Stop;

/// The writer's transaction, and the machines it draws; a lane move draws none.
struct Held<'a, 't> {
    transaction: &'a Transaction<'t>,
    machines: Option<&'a mut Machines>,
}

/// A compiled machine as History reads one.
struct Placed(Rc<machines::Drawn>);

impl Drawn for Placed {
    fn initial(&self) -> &str {
        self.0.initial()
    }

    fn target(&self, current: Option<&str>, event: &str) -> Result<Option<String>, Stop> {
        Ok(self.0.target(current, event).map(str::to_owned))
    }
}

impl Store for Held<'_, '_> {
    fn rows(&self, sql: &str, params: &[Option<&str>]) -> Result<Vec<Read>, Stop> {
        let mut statement = self.transaction.prepare_cached(sql)?;
        let columns = statement.column_count();
        let rows = statement
            .query_map(params_from_iter(params), |row| {
                (0..columns).map(|column| row.get(column)).collect()
            })?
            .collect::<rusqlite::Result<_>>()?;
        Ok(rows)
    }

    fn execute(&self, sql: &str, params: &[Option<&str>]) -> Result<usize, Stop> {
        let mut statement = self.transaction.prepare_cached(sql)?;
        Ok(statement.execute(params_from_iter(params))?)
    }

    fn machine_id(&self, name: &str) -> Result<String, Stop> {
        Ok(events::machine_id(self.transaction, name)?)
    }

    fn declare(&self, machine: &str, state: &str) -> Result<(), Stop> {
        let machine = events::machine_id(self.transaction, machine)?;
        Ok(events::declare_state(self.transaction, &machine, state)?)
    }

    fn queue(&self, stream: &str, event_id: &str, fields: &Value) -> Result<(), Stop> {
        events::queue(self.transaction, stream, event_id, fields)?;
        Ok(())
    }

    fn drawn(&mut self, name: &str) -> Result<Option<Rc<dyn Drawn>>, Stop> {
        let Some(machines) = &mut self.machines else {
            return Ok(None);
        };
        let drawn = machines.history(self.transaction, name)?;
        Ok(drawn.map(|drawn| Rc::new(Placed(drawn)) as Rc<dyn Drawn>))
    }

    fn warn(&self, message: &str) {
        eprintln!("starpulse-writer: {message}");
    }
}

/// `starpulse_history::record` on the writer's transaction.
pub(crate) fn record(
    transaction: &Transaction,
    machines: &mut Machines,
    event_id: &str,
    fields: &Map<String, Value>,
    edge: Option<&(String, String)>,
) -> Result<(), Stop> {
    let mut held = Held {
        transaction,
        machines: Some(machines),
    };
    starpulse_history::record(&mut held, event_id, fields, edge)
}

/// `starpulse_history::lane` on the writer's transaction.
pub(crate) fn lane(
    transaction: &Transaction,
    event_id: &str,
    task: &str,
    status: &str,
    at: f64,
    actor: Option<&str>,
    entry: Option<&Map<String, Value>>,
) -> Result<bool, Stop> {
    let held = Held {
        transaction,
        machines: None,
    };
    starpulse_history::lane(&held, event_id, task, status, at, actor, entry)
}
