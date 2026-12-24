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
