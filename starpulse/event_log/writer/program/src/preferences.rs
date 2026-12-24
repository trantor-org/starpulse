//! The kept preference row: read, patched, judged by `starpulse-contracts` and written back.

use rusqlite::{OptionalExtension, Transaction};
use serde_json::{Map, Value};
use starpulse_contracts::preferences::{Preferences, faults};

use crate::refusal::Invalid;
use crate::writes::{Stop, to_text, upsert};

fn kept(transaction: &Transaction) -> rusqlite::Result<Preferences> {
    let row = transaction
        .query_row(
            "SELECT scale, motion, opens_on, density, clock, theme_pack, theme_background, theme_imported, \
             starmap_keep, starmap_hours, kanban_keep, kanban_hours FROM ui_preferences WHERE slot = 1",
            [],
            |row| {
                let imported: String = row.get(7)?;
                Ok(Preferences {
                    scale: row.get(0)?,
                    motion: row.get(1)?,
                    opens_on: row.get(2)?,
                    density: row.get(3)?,
                    clock: row.get(4)?,
                    theme_pack: row.get(5)?,
                    theme_background: row.get(6)?,
                    // a row no reader can parse holds no import
                    theme_imported: serde_json::from_str(&imported).unwrap_or_default(),
                    starmap_keep: row.get(8)?,
                    starmap_hours: row.get(9)?,
                    kanban_keep: row.get(10)?,
                    kanban_hours: row.get(11)?,
                })
            },
        )
        .optional()?;
    Ok(row.unwrap_or_default())
}

/// Judge the row `patch` leaves over the one kept and, unless `judge_only`, keep it.
pub(crate) fn patch(
    transaction: &Transaction,
    patch: &Map<String, Value>,
    judge_only: bool,
) -> Result<(), Stop> {
    let Ok(Value::Object(mut row)) = serde_json::to_value(kept(transaction)?) else {
        unreachable!("a struct serializes as an object");
    };
    row.extend(patch.clone());
    let merged: Preferences = serde_json::from_value(Value::Object(row))
        .map_err(|error| Stop::Malformed(error.to_string()))?;
    let faults = faults(&merged);
    if let Some(first) = faults.first() {
        let message = first["msg"].as_str().unwrap_or_default().to_owned();
        let mut invalid = Invalid::new("invalid_body", message);
        invalid.faults = faults;
        return Err(invalid.into());
    }
    if judge_only {
        return Ok(());
    }
    let imported = to_text(&merged.theme_imported);
    Ok(upsert(
        transaction,
        "ui_preferences",
        "slot",
        &1,
        &[
            ("scale", &merged.scale),
            ("motion", &merged.motion),
            ("opens_on", &merged.opens_on),
            ("density", &merged.density),
            ("clock", &merged.clock),
            ("theme_pack", &merged.theme_pack),
            ("theme_background", &merged.theme_background),
            ("theme_imported", &imported),
            ("starmap_keep", &merged.starmap_keep),
            ("starmap_hours", &merged.starmap_hours),
            ("kanban_keep", &merged.kanban_keep),
            ("kanban_hours", &merged.kanban_hours),
        ],
    )?)
}
