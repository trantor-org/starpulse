//! The scheduler settings, one row, and the rules of each of its setters, which the writer and Python both judge with.

use std::fs::File;
use std::io::Read;
use std::path::Path;

use rusqlite::types::Value as Cell;
use rusqlite::{OptionalExtension, Transaction};
use serde_json::{Map, Value};
use starpulse_engine::refusal::{Invalid, quoted, repr};
use starpulse_engine::values::dimension::{CPU, MEMORY};
use starpulse_engine::{Stop, cell, upsert};
use starpulse_harness::harness::HARNESSES;

/// Where Python's `zoneinfo` looks for a zone.
const ZONE_DIRS: [&str; 4] = [
    "/usr/share/zoneinfo",
    "/usr/lib/zoneinfo",
    "/usr/share/lib/zoneinfo",
    "/etc/zoneinfo",
];

fn column_of(harness: &str) -> &'static str {
    match harness {
        "cursor" => "session_cap_cursor",
        "grok" => "session_cap_grok",
        _ => "session_cap_claude_code",
    }
}

/// The harness the scheduler starts sessions on.
///
/// # Errors
/// What the store answers when the row cannot be read.
pub fn selected(transaction: &Transaction) -> rusqlite::Result<String> {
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
///
/// # Errors
/// What the store answers when the row cannot be written.
pub fn put(transaction: &Transaction, changes: &Map<String, Value>) -> Result<(), Stop> {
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
///
/// # Errors
/// A refusal for a name that is no harness or cannot start sessions, or what `can_start` failed with.
pub fn harness(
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

/// The refusal of a session cap that `shown` spells.
#[must_use]
pub fn cap_refusal(shown: &str) -> Invalid {
    Invalid::setting(format!(
        "session cap must be a whole number above zero; got {shown}"
    ))
}

fn whole_cap(value: &Value) -> Result<(), Invalid> {
    if value.as_i64().is_some_and(|cap| cap > 0) {
        return Ok(());
    }
    Err(cap_refusal(&repr(value)))
}

/// The change that keeps `cap` as `harness`'s, or with null clears it.
///
/// # Errors
/// A refusal for a name that is no harness, or a cap that is not a whole number above zero.
pub fn session_cap(harness: &str, cap: &Value) -> Result<Map<String, Value>, Invalid> {
    known(&Value::from(harness))?;
    if !cap.is_null() {
        whole_cap(cap)?;
    }
    Ok(Map::from_iter([(
        column_of(harness).to_owned(),
        cap.clone(),
    )]))
}

/// The refusal of a `name` limit that `shown` spells.
#[must_use]
pub fn limit_refusal(name: &str, shown: &str) -> Invalid {
    Invalid::setting(format!(
        "{name} limit must be a percent above 0 and at most 100; got {shown}"
    ))
}

fn percent(name: &str, value: &Value) -> Result<(), Invalid> {
    if value
        .as_f64()
        .is_some_and(|limit| limit > 0.0 && limit <= 100.0)
    {
        return Ok(());
    }
    Err(limit_refusal(name, &repr(value)))
}

/// The changes that keep each of `limits`, or with null clear it.
///
/// # Errors
/// A refusal for a name but cpu or memory, or a limit that is not a percent above 0.
pub fn limits(limits: &Map<String, Value>) -> Result<Map<String, Value>, Invalid> {
    limits
        .iter()
        .map(|(name, value)| {
            if !matches!(name.as_str(), CPU | MEMORY) {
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
///
/// # Errors
/// A refusal naming the part of the window that is not one.
pub fn quiet_hours(window: &Value) -> Result<Map<String, Value>, Invalid> {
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
            "quiet hours timezone must be an IANA zone name such as Europe/Berlin; got {}",
            repr(&entries["timezone"])
        )));
    }
    Ok(columns(&|part| entries[part].clone()))
}
