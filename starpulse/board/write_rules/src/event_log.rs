//! What a Board write asks of the event code. That code keeps History, which stands above the Board, so the writer
//! program hands each write its own.

use rusqlite::Transaction;
use serde_json::{Map, Value};
use starpulse_engine::Stop;

pub trait EventLog {
    /// Set the card of task `key` from the machine rows it holds.
    fn restate_phase(&mut self, transaction: &Transaction, key: &str) -> Result<(), Stop>;

    /// Record the move `(event_id, task, status)` into the lane `status` at `at`, logging `entry` when the move is
    /// logged.
    fn lane(
        &mut self,
        transaction: &Transaction,
        moved: (&str, &str, &str),
        at: f64,
        actor: &str,
        entry: Option<&Map<String, Value>>,
    ) -> Result<(), Stop>;

    /// Append the `machine:events` entry `fields` and place it, answering whether it is new.
    fn append(
        &mut self,
        transaction: &Transaction,
        event_id: &str,
        fields: &Map<String, Value>,
        edge: Option<&(String, String)>,
    ) -> Result<bool, Stop>;
}

/// The part of the event code a create asks for, on the store `Db` it writes: the writer's `EventLog` on its
/// transaction, or a Python caller's on its connection.
pub trait FilingLog<Db: ?Sized> {
    /// `EventLog::restate_phase`.
    fn restate_phase(&mut self, db: &Db, key: &str) -> Result<(), Stop>;

    /// `EventLog::lane`.
    fn lane(
        &mut self,
        db: &Db,
        moved: (&str, &str, &str),
        at: f64,
        actor: &str,
        entry: Option<&Map<String, Value>>,
    ) -> Result<(), Stop>;
}

impl<'t, L: EventLog + ?Sized> FilingLog<Transaction<'t>> for L {
    fn restate_phase(&mut self, db: &Transaction<'t>, key: &str) -> Result<(), Stop> {
        EventLog::restate_phase(self, db, key)
    }

    fn lane(
        &mut self,
        db: &Transaction<'t>,
        moved: (&str, &str, &str),
        at: f64,
        actor: &str,
        entry: Option<&Map<String, Value>>,
    ) -> Result<(), Stop> {
        EventLog::lane(self, db, moved, at, actor, entry)
    }
}
