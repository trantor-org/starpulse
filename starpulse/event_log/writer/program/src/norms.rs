//! The stored spend norms and records, the twin of `KeepSpendNorm` in `event_log/writer/writes.py`.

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
    #[serde(default)]
    built: String,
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
struct SpendRecord {
    task_id: String,
    finished_on: String,
    kind: String,
    size: i64,
    profile: String,
    steps: i64,
    wte: f64,
    norm: Option<f64>,
    steps_median: Option<f64>,
    wte_per_step_median: Option<f64>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct SpendRecordPhases {
    task_id: String,
    phases: String,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct SpendStepMedian {
    kind: String,
    size: i64,
    profile: String,
    steps: Option<f64>,
    wte_per_step: Option<f64>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct KeepSpendNorm {
    tasks: Vec<String>,
    cells: Vec<(String, i64)>,
    weights: Vec<SpendWeight>,
    norms: Vec<SpendMedian>,
    #[serde(default)]
    recorded: Vec<String>,
    #[serde(default)]
    records: Vec<SpendRecord>,
    #[serde(default)]
    phased: Vec<String>,
    #[serde(default)]
    phases: Vec<SpendRecordPhases>,
    #[serde(default)]
    stepped: Vec<(String, i64)>,
    #[serde(default)]
    medians: Vec<SpendStepMedian>,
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
            "INSERT INTO spend_weights (id, task_id, phase, kind, size, finished_on, profile, wte, steps, built) \
             VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10)",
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
                row.built,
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
        self.keep_records(transaction)?;
        self.keep_phases(transaction)
    }

    fn keep_phases(&self, transaction: &Transaction) -> Result<(), Stop> {
        let mut unphase =
            transaction.prepare_cached("DELETE FROM spend_record_phases WHERE task_id = ?1")?;
        for task in &self.phased {
            unphase.execute([task])?;
        }
        let mut phase = transaction.prepare_cached(
            "INSERT INTO spend_record_phases (id, task_id, phases) VALUES (?1, ?2, ?3)",
        )?;
        for row in &self.phases {
            phase.execute(params![Uuid::now_v7().to_string(), row.task_id, row.phases])?;
        }
        Ok(())
    }

    fn keep_records(&self, transaction: &Transaction) -> Result<(), Stop> {
        let mut unrecord =
            transaction.prepare_cached("DELETE FROM spend_records WHERE task_id = ?1")?;
        for task in &self.recorded {
            unrecord.execute([task])?;
        }
        let mut unstep = transaction
            .prepare_cached("DELETE FROM spend_step_medians WHERE kind = ?1 AND size = ?2")?;
        for (kind, size) in &self.stepped {
            unstep.execute(params![kind, size])?;
        }
        let mut record = transaction.prepare_cached(
            "INSERT INTO spend_records (id, task_id, finished_on, kind, size, profile, steps, wte, norm, \
             steps_median, wte_per_step_median) VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?11)",
        )?;
        for row in &self.records {
            record.execute(params![
                Uuid::now_v7().to_string(),
                row.task_id,
                row.finished_on,
                row.kind,
                row.size,
                row.profile,
                row.steps,
                row.wte,
                row.norm,
                row.steps_median,
                row.wte_per_step_median,
            ])?;
        }
        let mut step = transaction.prepare_cached(
            "INSERT INTO spend_step_medians (id, kind, size, profile, steps, wte_per_step) \
             VALUES (?1, ?2, ?3, ?4, ?5, ?6)",
        )?;
        for row in &self.medians {
            step.execute(params![
                Uuid::now_v7().to_string(),
                row.kind,
                row.size,
                row.profile,
                row.steps,
                row.wte_per_step,
            ])?;
        }
        Ok(())
    }
}
