//! The stored spend norms, the twin of `KeepSpendNorm` in `event_log/writer/writes.py`.

use rusqlite::{Transaction, params};
use serde::Deserialize;
use uuid::Uuid;

use crate::writes::Stop;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct SpendWeight {
    task_id: String,
    kind: String,
    size: i64,
    phase: String,
    profile: String,
    finished_on: String,
    wte: f64,
    steps: i64,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct SpendMedian {
    kind: String,
    size: i64,
    phase: String,
    profile: String,
    finished_on: String,
    median: f64,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct KeepSpendNorm {
    tasks: Vec<String>,
    cells: Vec<(String, i64)>,
    weights: Vec<SpendWeight>,
    norms: Vec<SpendMedian>,
}

impl KeepSpendNorm {
    pub(crate) fn apply(&self, transaction: &Transaction) -> Result<(), Stop> {
        let mut unweigh =
            transaction.prepare_cached("DELETE FROM spend_weights WHERE task_id = ?1")?;
        for task in &self.tasks {
            unweigh.execute([task])?;
        }
        let mut unnorm =
            transaction.prepare_cached("DELETE FROM spend_norms WHERE kind = ?1 AND size = ?2")?;
        for (kind, size) in &self.cells {
            unnorm.execute(params![kind, size])?;
        }
        let mut weigh = transaction.prepare_cached(
            "INSERT INTO spend_weights (id, task_id, phase, kind, size, finished_on, profile, wte, steps) \
             VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9)",
        )?;
        for row in &self.weights {
            weigh.execute(params![
                Uuid::now_v7().to_string(),
                row.task_id,
                row.phase,
                row.kind,
                row.size,
                row.finished_on,
                row.profile,
                row.wte,
                row.steps,
            ])?;
        }
        let mut norm = transaction.prepare_cached(
            "INSERT INTO spend_norms (id, kind, size, phase, profile, finished_on, median) \
             VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7)",
        )?;
        for row in &self.norms {
            norm.execute(params![
                Uuid::now_v7().to_string(),
                row.kind,
                row.size,
                row.phase,
                row.profile,
                row.finished_on,
                row.median,
            ])?;
        }
        Ok(())
    }
}
