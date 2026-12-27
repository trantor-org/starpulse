//! The settled spend rows, the twin of `KeepSettledSpend` in `event_log/writer/writes.py`.

use rusqlite::{Transaction, params};
use serde::Deserialize;
use uuid::Uuid;

use crate::writes::Stop;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Row {
    task: String,
    settled_on: String,
    profile: String,
    ratio: f64,
    wte: f64,
    steps: i64,
    steps_ratio: Option<f64>,
    wps_ratio: Option<f64>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct KeepSettledSpend {
    rows: Vec<Row>,
    forget_before: Option<String>,
}

impl KeepSettledSpend {
    pub(crate) fn apply(&self, transaction: &Transaction) -> Result<(), Stop> {
        for row in &self.rows {
            transaction.execute(
                "INSERT INTO settled_spend (id, task_id, settled_on, profile, ratio, wte, steps, steps_ratio, wps_ratio) \
                 SELECT ?1, id, ?3, ?4, ?5, ?6, ?7, ?8, ?9 \
                 FROM tasks WHERE \"key\" = ?2 ON CONFLICT (task_id) DO UPDATE SET settled_on = excluded.settled_on, \
                 profile = excluded.profile, ratio = excluded.ratio, wte = excluded.wte, steps = excluded.steps, \
                 steps_ratio = excluded.steps_ratio, wps_ratio = excluded.wps_ratio",
                params![
                    Uuid::now_v7().to_string(),
                    row.task,
                    row.settled_on,
                    row.profile,
                    row.ratio,
                    row.wte,
                    row.steps,
                    row.steps_ratio,
                    row.wps_ratio,
                ],
            )?;
        }
        if let Some(before) = &self.forget_before {
            transaction.execute("DELETE FROM settled_spend WHERE settled_on < ?1", [before])?;
        }
        Ok(())
    }
}
