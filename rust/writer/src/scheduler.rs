//! The scheduler settings, one row, and the rules of each of its setters: the twins of `starpulse/scheduler/model`.

use std::fs::File;
use std::io::Read;
use std::path::Path;

use rusqlite::types::Value as Cell;
use rusqlite::{OptionalExtension, Transaction};
use serde_json::{Map, Value};

use crate::refusal::{Invalid, quoted, repr};
use crate::writes::{Stop, upsert};

/// The harnesses StarPulse knows, as `starpulse.contracts.store_values.Harness` lists them.
pub(crate) const HARNESSES: [&str; 2] = ["claude-code", "cursor"];

/// Where Python's `zoneinfo` looks for a zone.
const ZONE_DIRS: [&str; 4] = [
    "/usr/share/zoneinfo",
    "/usr/lib/zoneinfo",
    "/usr/share/lib/zoneinfo",
    "/etc/zoneinfo",
];

fn column_of(harness: &str) -> &'static str {
    if harness == "cursor" {
        "session_cap_cursor"
    } else {
        "session_cap_claude_code"
    }
}

/// The harness the scheduler starts sessions on.
pub(crate) fn selected(transaction: &Transaction) -> rusqlite::Result<String> {
    let kept = transaction
        .query_row(
            "SELECT harness FROM scheduler_settings WHERE slot = 1",
            [],
            |row| row.get::<_, Option<String>>(0),
        )
        .optional()?
        .flatten();
    Ok(kept.unwrap_or_else(|| HARNESSES[0].to_owned()))
}

/// Set `changes`, each a column its writer judged, leaving the others.
pub(crate) fn put(transaction: &Transaction, changes: &Map<String, Value>) -> Result<(), Stop> {
    let cells: Vec<(&str, Cell)> = changes
        .iter()
        .map(|(column, value)| (column.as_str(), cell(value)))
        .collect();
    let columns: Vec<(&str, &dyn rusqlite::ToSql)> = cells
        .iter()
        .map(|(column, value)| (*column, value as &dyn rusqlite::ToSql))
        .collect();
    Ok(upsert(
        transaction,
        "scheduler_settings",
        "slot",
        &1,
        &columns,
    )?)
}

pub(crate) fn cell(value: &Value) -> Cell {
    match value {
        Value::Bool(flag) => Cell::Integer(i64::from(*flag)),
        Value::Number(number) => number
            .as_i64()
            .map(Cell::Integer)
            .or_else(|| number.as_f64().map(Cell::Real))
            .unwrap_or(Cell::Null),
        Value::String(text) => Cell::Text(text.clone()),
        _ => Cell::Null,
    }
}

/// Whether `text` is a time of day as `HH:MM`.
fn clock(text: &str) -> bool {
    let &[h1, h2, b':', m1, m2] = text.as_bytes() else {
        return false;
    };
    [h1, h2, m1, m2].iter().all(u8::is_ascii_digit) && (h1, h2) < (b'2', b'4') && m1 < b'6'
}

/// Whether `name` is a zone of the host's time zone database.
fn zone(name: &str) -> bool {
    let normal = name.split('/').all(|part| !matches!(part, "" | "." | ".."));
    let tzif = |directory: &&str| {
        let mut magic = [0; 4];
        File::open(Path::new(directory).join(name))
            .and_then(|mut file| file.read_exact(&mut magic))
            .is_ok_and(|()| &magic == b"TZif")
    };
    normal && ZONE_DIRS.iter().any(tzif)
}

fn known(harness: &Value) -> Result<&str, Invalid> {
    harness
        .as_str()
        .filter(|name| HARNESSES.contains(name))
        .ok_or_else(|| Invalid::setting(format!("harness must be one of {}", HARNESSES.join(", "))))
}

/// The harness `value` names, which `can_start` must hold.
pub(crate) fn harness(
    value: &Value,
    can_start: impl FnOnce(&str) -> rusqlite::Result<bool>,
) -> Result<Map<String, Value>, Stop> {
    let name = known(value)?;
    if !can_start(name)? {
        let error = format!(
            "harness must be one that can start sessions, not {}",
            quoted(name)
        );
        return Err(Invalid::setting(error).into());
    }
    Ok(Map::from_iter([("harness".to_owned(), Value::from(name))]))
}

fn whole_cap(value: &Value) -> Result<(), Invalid> {
    if value.as_i64().is_some_and(|cap| cap > 0) {
        return Ok(());
    }
    Err(Invalid::setting(format!(
        "session cap must be a whole number above zero; got {}",
        repr(value)
    )))
}

/// The change that keeps `cap` as `harness`'s, or with null clears it.
pub(crate) fn session_cap(harness: &str, cap: &Value) -> Result<Map<String, Value>, Invalid> {
    known(&Value::from(harness))?;
    if !cap.is_null() {
        whole_cap(cap)?;
    }
    Ok(Map::from_iter([(
        column_of(harness).to_owned(),
        cap.clone(),
    )]))
}

fn percent(name: &str, value: &Value) -> Result<(), Invalid> {
    if value
        .as_f64()
        .is_some_and(|limit| limit > 0.0 && limit <= 100.0)
    {
        return Ok(());
    }
    Err(Invalid::setting(format!(
        "{name} limit must be a percent above 0 and at most 100; got {}",
        repr(value)
    )))
}

/// The changes that keep each of `limits`, or with null clear it.
pub(crate) fn limits(limits: &Map<String, Value>) -> Result<Map<String, Value>, Invalid> {
    limits
        .iter()
        .map(|(name, value)| {
            if !matches!(name.as_str(), "cpu" | "memory") {
                return Err(Invalid::setting(format!(
                    "{name} has no limit to set; only cpu and memory do"
                )));
            }
            if !value.is_null() {
                percent(name, value)?;
            }
            Ok((format!("{name}_limit"), value.clone()))
        })
        .collect()
}

/// The changes that keep `window` as the quiet hours, or with null clear them.
pub(crate) fn quiet_hours(window: &Value) -> Result<Map<String, Value>, Invalid> {
    const PARTS: [&str; 3] = ["start", "end", "timezone"];
    let columns = |of: &dyn Fn(&str) -> Value| {
        PARTS
            .iter()
            .map(|part| (format!("quiet_{part}"), of(part)))
            .collect()
    };
    if window.is_null() {
        return Ok(columns(&|_| Value::Null));
    }
    let entries = window
        .as_object()
        .filter(|entries| {
            entries.len() == PARTS.len() && PARTS.iter().all(|part| entries.contains_key(*part))
        })
        .ok_or_else(|| {
            Invalid::setting(
                r#"quiet hours take {"start": "HH:MM", "end": "HH:MM", "timezone": "<IANA zone>"}"#,
            )
        })?;
    for part in ["start", "end"] {
        if !entries[part].as_str().is_some_and(clock) {
            return Err(Invalid::setting(format!(
                "quiet hours {part} must be a time of day as HH:MM; got {}",
                repr(&entries[part])
            )));
        }
    }
    if entries["start"] == entries["end"] {
        return Err(Invalid::setting("quiet hours start and end must differ"));
    }
    if !entries["timezone"].as_str().is_some_and(zone) {
        return Err(Invalid::setting(format!(
            "quiet hours timezone must be an IANA zone name such as America/Phoenix; got {}",
            repr(&entries["timezone"])
        )));
    }
    Ok(columns(&|part| entries[part].clone()))
}
