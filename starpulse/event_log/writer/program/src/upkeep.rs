//! The store's upkeep, the twins of `event_log/writer/upkeep.py` and `event_log/readmodel/upkeep.py`: what a start
//! repairs, what the retention prune deletes and the outbox rows the relay has published.

use std::collections::BTreeMap;

use rusqlite::{Transaction, params};
use serde::Deserialize;
use serde_json::{Value, json};
use starpulse_events::Kept;
use uuid::Uuid;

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
pub(crate) struct CopyMachineRows {
    machine: String,
    rows: BTreeMap<String, Option<Kept>>,
}

impl CopyMachineRows {
    pub(crate) fn apply(&self, transaction: &Transaction) -> Result<(), Stop> {
        for (task, kept) in &self.rows {
            starpulse_events::copy(transaction, &self.machine, task, kept.clone())?;
        }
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

/// The relay's own delete, which no caller sends.
pub(crate) struct SettleOutbox {
    pub(crate) published: Vec<String>,
}

impl SettleOutbox {
    pub(crate) fn apply(&self, transaction: &Transaction) -> Result<(), Stop> {
        transaction.execute(
            "DELETE FROM event_outbox WHERE event_id IN (SELECT value FROM json_each(?1))",
            [to_text(&self.published)],
        )?;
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
        let mut paths = doc_paths(transaction, "task_id", &uuids)?;
        let newest: Option<i64> =
            transaction.query_row("SELECT max(seq) FROM tasks", [], |row| row.get(0))?;
        transaction.execute(
            "DELETE FROM tasks WHERE id IN (SELECT value FROM json_each(?1))",
            [&uuids],
        )?;
        if !chosen.is_empty() {
            // A follower's cursor is the newest sequence, so a row keeps it and the next write lands above.
            transaction.execute(
                "UPDATE tasks SET seq = ?1 WHERE id = (SELECT id FROM tasks ORDER BY seq DESC LIMIT 1) \
                 AND seq < ?1",
                [newest],
            )?;
            let id = format!("task:pruned:{}", Uuid::now_v7().simple());
            events::queue(transaction, "task:pruned", &id, &json!({"tasks": chosen}))?;
        }
        let mut pulls = 0;
        let mut milestones = Vec::new();
        if chosen.len() < PRUNE_BATCH as usize {
            pulls = transaction.execute(
                "DELETE FROM pull_requests WHERE state IN ('MERGED', 'CLOSED') AND updated_on < ?1 \
                 AND NOT EXISTS (SELECT 1 FROM task_links WHERE pull_request_id = pull_requests.id)",
                [&self.closed_before],
            )?;
            milestones = self.drop_milestones(transaction, &mut paths)?;
        }
        Ok(json!({"tasks": chosen.len(), "pulls": pulls, "milestones": milestones, "paths": paths}))
    }

    /// Delete the milestones that hold no task and closed, or were archived, before the cutoff, adding their docs'
    /// paths to `paths`; their keys.
    fn drop_milestones(
        &self,
        transaction: &Transaction,
        paths: &mut Vec<String>,
    ) -> Result<Vec<String>, Stop> {
        let (ids, keys): (Vec<String>, Vec<String>) = transaction
            .prepare(
                "SELECT id, \"key\" FROM milestones \
                 WHERE NOT EXISTS (SELECT 1 FROM tasks WHERE milestone_id = milestones.id) \
                 AND CASE WHEN archived THEN coalesce(archived_on, closed_on, at) ELSE closed_on END < ?1 \
                 LIMIT ?2",
            )?
            .query_map(params![self.entered_before, PRUNE_BATCH], |row| {
                Ok((row.get(0)?, row.get(1)?))
            })?
            .collect::<rusqlite::Result<Vec<(String, String)>>>()?
            .into_iter()
            .unzip();
        if ids.is_empty() {
            return Ok(keys);
        }
        let ids = to_text(&ids);
        paths.append(&mut doc_paths(transaction, "milestone_id", &ids)?);
        // the counter keeps a deleted key from being issued again, as it does a task's
        transaction.execute(
            "INSERT INTO task_counters (id, prefix, last_number) SELECT ?1, 'm', max(CAST(substr(\"key\", 3) AS INTEGER)) \
             FROM milestones WHERE id IN (SELECT value FROM json_each(?2)) \
             ON CONFLICT (prefix) DO UPDATE SET last_number = max(last_number, excluded.last_number)",
            params![Uuid::now_v7().to_string(), ids],
        )?;
        transaction.execute(
            "DELETE FROM milestones WHERE id IN (SELECT value FROM json_each(?1))",
            [&ids],
        )?;
        Ok(keys)
    }
}

/// The paths of the docs that the rows `ids` name in `owner` hold.
fn doc_paths(transaction: &Transaction, owner: &str, ids: &str) -> Result<Vec<String>, Stop> {
    Ok(transaction
        .prepare(&format!(
            "SELECT path FROM documents WHERE {owner} IN (SELECT value FROM json_each(?1))"
        ))?
        .query_map([ids], |row| row.get(0))?
        .collect::<rusqlite::Result<_>>()?)
}
