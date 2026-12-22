//! The store's upkeep, the twins of `event_log/writer/upkeep.py` and `event_log/readmodel/upkeep.py`: what a start
//! repairs, what the retention prune deletes and the outbox rows a relay has settled.

use std::collections::BTreeMap;

use rusqlite::{Transaction, params};
use serde::Deserialize;
use serde_json::{Value, json};

use crate::events;
use crate::writes::{Stop, to_text, upsert};

/// The tasks one prune deletes, so a write waits on it only that long.
const PRUNE_BATCH: u32 = 200;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct DeclareMachines {
    machines: BTreeMap<String, Vec<String>>,
}

impl DeclareMachines {
    pub(crate) fn apply(&self, transaction: &Transaction) -> Result<(), Stop> {
        for (machine, states) in &self.machines {
            let id = events::machine_id(transaction, machine)?;
            for state in states {
                events::declare_state(transaction, &id, state)?;
            }
        }
        Ok(())
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct DropMachineRows {
    machine: String,
}

impl DropMachineRows {
    pub(crate) fn apply(&self, transaction: &Transaction) -> Result<(), Stop> {
        transaction.execute(
            "DELETE FROM machine_tasks WHERE machine_id = (SELECT id FROM machines WHERE name = ?1)",
            [&self.machine],
        )?;
        Ok(())
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct PutGeometry {
    level: String,
    version: String,
    layout: Vec<Value>,
    updated_on: String,
}

impl PutGeometry {
    pub(crate) fn apply(&self, transaction: &Transaction) -> Result<(), Stop> {
        upsert(
            transaction,
            "machine_geometry",
            "level",
            &self.level,
            &[
                ("version", &self.version),
                ("layout", &to_text(&self.layout)),
                ("updated_on", &self.updated_on),
            ],
        )?;
        Ok(())
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct SettleOutbox {
    published: Vec<String>,
    relay: Option<String>,
    failed: Option<Vec<String>>,
}

impl SettleOutbox {
    pub(crate) fn apply(&self, transaction: &Transaction) -> Result<(), Stop> {
        transaction.execute(
            "DELETE FROM event_outbox WHERE event_id IN (SELECT value FROM json_each(?1))",
            [to_text(&self.published)],
        )?;
        if let Some(relay) = &self.relay {
            transaction.execute(
                "UPDATE event_outbox SET claimed_by = NULL WHERE claimed_by = ?1 \
                 AND (?2 IS NULL OR event_id IN (SELECT value FROM json_each(?2)))",
                params![relay, self.failed.as_ref().map(to_text)],
            )?;
        }
        Ok(())
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Prune {
    done: String,
    entered_before: String,
    closed_before: String,
}

impl Prune {
    pub(crate) fn apply(&self, transaction: &Transaction) -> Result<Value, Stop> {
        let chosen: Vec<String> = transaction
            .prepare(
                "SELECT id FROM tasks WHERE (state_id = (SELECT s.id FROM machine_states s \
                 JOIN machines m ON m.id = s.machine_id WHERE m.name = 'board' AND s.key = ?1) \
                 OR state_id IN (SELECT id FROM machine_states WHERE role = 'final')) \
                 AND entered_on < ?2 LIMIT ?3",
            )?
            .query_map(
                params![self.done, self.entered_before, PRUNE_BATCH],
                |row| row.get(0),
            )?
            .collect::<rusqlite::Result<_>>()?;
        let uuids = to_text(&chosen);
        let paths: Vec<String> = transaction
            .prepare(
                "SELECT path FROM documents WHERE task_id IN (SELECT value FROM json_each(?1))",
            )?
            .query_map([&uuids], |row| row.get(0))?
            .collect::<rusqlite::Result<_>>()?;
        transaction.execute(
            "DELETE FROM tasks WHERE id IN (SELECT value FROM json_each(?1))",
            [&uuids],
        )?;
        let pulls = if chosen.len() < PRUNE_BATCH as usize {
            transaction.execute(
                "DELETE FROM pull_requests WHERE state IN ('MERGED', 'CLOSED') AND updated_on < ?1 \
                 AND NOT EXISTS (SELECT 1 FROM task_links WHERE pull_request_id = pull_requests.id)",
                [&self.closed_before],
            )?
        } else {
            0
        };
        Ok(json!({"tasks": chosen.len(), "pulls": pulls, "paths": paths}))
    }
}
