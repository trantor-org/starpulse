//! The harness config, one row per harness: what a config must say, and the change of the kept one that
//! `HarnessSettings` asks for.

use std::collections::HashMap;

use rusqlite::Transaction;
use serde::Serialize;
use serde_json::{Map, Value, json};
use starpulse_engine::refusal::{Invalid, quoted, truthy};
use starpulse_engine::{Stop, from_text, to_text};
use uuid::Uuid;

/// The harnesses StarPulse knows, as `starpulse.contracts.sessions.harness.Harness` lists them.
pub const HARNESSES: [&str; 3] = ["claude-code", "cursor", "grok"];

/// A config that parses: the tiers in order and one row per harness.
#[derive(Serialize)]
pub struct Config {
    tiers: Vec<String>,
    harnesses: Vec<Row>,
}

impl Config {
    fn starts(&self, name: &str) -> bool {
        self.harnesses
            .iter()
            .any(|row| row.harness == name && row.sessions)
    }
}

/// One harness of a config that parses.
#[derive(Serialize)]
struct Row {
    harness: String,
    label: String,
    sessions: bool,
    reason: Option<String>,
    /// Each tier in order, as the column keeps it.
    tiers: Map<String, Value>,
    usage_period: Option<String>,
    reset_day: Option<i64>,
}

/// The ways a harness's usage renews, as `starpulse.contracts.values.store_values.UsagePeriod` lists them.
const USAGE_PERIODS: [&str; 3] = ["FIVE_HOUR_WEEKLY", "WEEKLY", "MONTHLY"];

/// The usage period a harness declares and, for a monthly one, the day of the month it resets on.
fn usage_period(name: &str, raw: &Value) -> Result<(Option<String>, Option<i64>), String> {
    let given = |key: &str| raw.get(key).filter(|value| !value.is_null());
    let period = match given("usage_period") {
        None => None,
        Some(value) => Some(
            value
                .as_str()
                .filter(|period| USAGE_PERIODS.contains(period))
                .ok_or_else(|| {
                    format!(
                        "harness {name} usage_period must be one of {}",
                        USAGE_PERIODS.join(", ")
                    )
                })?,
        ),
    };
    let day = given("reset_day");
    let day = match period {
        Some("MONTHLY") => Some(
            day.and_then(Value::as_i64)
                .filter(|day| (1..=31).contains(day))
                .ok_or_else(|| {
                    format!(
                        "harness {name} has a MONTHLY usage_period, so it needs a reset_day from 1 to 31"
                    )
                })?,
        ),
        _ if day.is_some() => {
            return Err(format!(
                "harness {name}: only a MONTHLY usage_period takes a reset_day"
            ));
        }
        _ => None,
    };
    Ok((period.map(str::to_owned), day))
}

/// The names `value` lists, `None` when it is no list of non-empty strings.
fn names(value: &Value) -> Option<Vec<&str>> {
    value
        .as_array()?
        .iter()
        .map(|each| each.as_str().filter(|name| !name.is_empty()))
        .collect()
}

fn listed(names: &[&str]) -> String {
    if names.is_empty() {
        "none".to_owned()
    } else {
        names.join(", ")
    }
}

/// A per-effort table (`models` or `run_efforts`) in the order of `efforts`, null when the tier declares none.
fn per_effort(at: &str, raw: Option<&Value>, efforts: &[&str]) -> Result<Value, String> {
    let table = match raw {
        None | Some(Value::Null) => return Ok(Value::Null),
        Some(value) => value
            .as_object()
            .filter(|table| {
                table.iter().all(|(effort, name)| {
                    !effort.is_empty() && name.as_str().is_some_and(|name| !name.is_empty())
                })
            })
            .ok_or_else(|| format!("{at} must be a table of effort = name"))?,
    };
    let named: Vec<&str> = table.keys().map(String::as_str).collect();
    if !named.iter().all(|effort| efforts.contains(effort))
        || !efforts.iter().all(|effort| table.contains_key(*effort))
    {
        return Err(format!(
            "{at} must name each effort {}, not {}",
            listed(efforts),
            listed(&named)
        ));
    }
    let ordered: Map<String, Value> = efforts
        .iter()
        .map(|effort| ((*effort).to_owned(), table[*effort].clone()))
        .collect();
    Ok(if ordered.is_empty() {
        Value::Null
    } else {
        Value::Object(ordered)
    })
}

fn row(name: &str, raw: &Value, tiers: &[&str]) -> Result<Row, String> {
    let sessions = raw.get("sessions").is_some_and(truthy);
    let reason = raw.get("reason").and_then(Value::as_str);
    if !sessions && reason.is_none_or(str::is_empty) {
        return Err(format!(
            "harness {name} cannot start a session, so it needs a reason"
        ));
    }
    let none = Map::new();
    let declared = raw.get("tiers").and_then(Value::as_object).unwrap_or(&none);
    let defined: Vec<&str> = declared.keys().map(String::as_str).collect();
    if defined != tiers {
        return Err(format!(
            "harness {name} must define the tiers {}, not {}",
            tiers.join(", "),
            listed(&defined)
        ));
    }
    let mut parsed = Map::new();
    for (tier, spec) in declared {
        let at = format!("harness {name} tier {tier}");
        let model = spec
            .get("model")
            .and_then(Value::as_str)
            .filter(|model| !model.is_empty())
            .ok_or_else(|| format!("{at} needs a model"))?;
        let empty = json!([]);
        let efforts = names(spec.get("efforts").unwrap_or(&empty))
            .ok_or_else(|| format!("{at} efforts must be a list of names"))?;
        let models = per_effort(&format!("{at} models"), spec.get("models"), &efforts)?;
        let run_efforts = per_effort(
            &format!("{at} run_efforts"),
            spec.get("run_efforts"),
            &efforts,
        )?;
        parsed.insert(
            tier.clone(),
            json!({"model": model, "efforts": efforts, "models": models, "run_efforts": run_efforts}),
        );
    }
    let (usage_period, reset_day) = usage_period(name, raw)?;
    Ok(Row {
        usage_period,
        reset_day,
        harness: name.to_owned(),
        label: raw
            .get("label")
            .and_then(Value::as_str)
            .unwrap_or(name)
            .to_owned(),
        sessions,
        reason: reason.map(str::to_owned),
        tiers: parsed,
    })
}

/// The config a document in the harness file's shape declares, or what is wrong with it.
pub fn parse(raw: &Value) -> Result<Config, String> {
    let tiers = raw
        .get("tiers")
        .and_then(names)
        .filter(|tiers| !tiers.is_empty())
        .ok_or("tiers must be a non-empty list of names")?;
    let none = Map::new();
    let harnesses = match raw.get("harnesses") {
        None => &none,
        Some(value) => value
            .as_object()
            .ok_or("harnesses must be a table of harness = settings")?,
    };
    let rows: Result<Vec<Row>, String> = harnesses
        .iter()
        .map(|(name, spec)| {
            if !HARNESSES.contains(&name.as_str()) {
                return Err(format!(
                    "harness {} is not one of {}",
                    quoted(name),
                    HARNESSES.join(", ")
                ));
            }
            row(name, spec, &tiers)
        })
        .collect();
    Ok(Config {
        tiers: tiers.iter().map(|&tier| tier.to_owned()).collect(),
        harnesses: rows?,
    })
}

/// The rows kept, in the harness file's shape; `None` while none is.
fn stored(transaction: &Transaction) -> rusqlite::Result<Option<Value>> {
    let mut statement = transaction.prepare(
        "SELECT harness, label, sessions, reason, tiers, usage_period, reset_day \
         FROM harness_config ORDER BY rowid",
    )?;
    let mut rows = statement.query([])?;
    let mut tiers = None;
    let mut harnesses = Map::new();
    while let Some(row) = rows.next()? {
        let kept: String = row.get(4)?;
        let mut specs: Map<String, Value> = from_text(4, &kept)?;
        for spec in specs.values_mut() {
            if let Some(spec) = spec.as_object_mut() {
                spec.retain(|_, value| !value.is_null());
            }
        }
        tiers.get_or_insert_with(|| specs.keys().cloned().collect::<Vec<_>>());
        harnesses.insert(
            row.get(0)?,
            json!({
                "label": row.get::<_, String>(1)?,
                "sessions": row.get::<_, bool>(2)?,
                "reason": row.get::<_, Option<String>>(3)?,
                "tiers": specs,
                "usage_period": row.get::<_, Option<String>>(5)?,
                "reset_day": row.get::<_, Option<i64>>(6)?,
            }),
        );
    }
    Ok(tiers.map(|tiers| json!({"tiers": tiers, "harnesses": harnesses})))
}

/// The id of each harness kept.
fn ids(transaction: &Transaction) -> rusqlite::Result<HashMap<String, String>> {
    let mut statement = transaction.prepare("SELECT harness, id FROM harness_config")?;
    let rows = statement.query_map([], |row| Ok((row.get(0)?, row.get(1)?)))?;
    rows.collect()
}

/// The kept config, or `declared` while none is kept or the kept one no longer parses.
fn current(transaction: &Transaction, declared: &Value) -> rusqlite::Result<Value> {
    Ok(stored(transaction)?
        .filter(|kept| parse(kept).is_ok())
        .unwrap_or_else(|| declared.clone()))
}

/// Whether a session can start on `name` under the config in force.
pub fn can_start(
    transaction: &Transaction,
    declared: &Value,
    name: &str,
) -> rusqlite::Result<bool> {
    let current = current(transaction, declared)?;
    Ok(parse(&current).is_ok_and(|config| config.starts(name)))
}

/// A change of the config in force: the tiers and each harness named replace its own, and the rest stand.
pub struct Patch<'a> {
    pub tiers: Option<&'a Vec<Value>>,
    pub harnesses: &'a [Map<String, Value>],
    /// The harness the scheduler is left on, when it must be one that can start sessions.
    pub selected: Option<&'a str>,
    /// The config the file declares, which holds while none is kept.
    pub declared: &'a Value,
}

/// Keep the config `patch` leaves, when it parses and leaves the scheduler on a harness that starts sessions.
pub fn patch(transaction: &Transaction, patch: &Patch) -> Result<(), Stop> {
    let mut config = current(transaction, patch.declared)?;
    if let Some(tiers) = patch.tiers {
        config["tiers"] = Value::from(tiers.clone());
    }
    for harness in patch.harnesses {
        let mut body = harness.clone();
        let name = body
            .remove("name")
            .and_then(|name| name.as_str().map(str::to_owned))
            .ok_or_else(|| Stop::Malformed("a harness has no name".to_owned()))?;
        config["harnesses"][name] = Value::Object(body);
    }
    let parsed = parse(&config).map_err(Invalid::setting)?;
    if let Some(chosen) = patch.selected
        && !parsed.starts(chosen)
    {
        let error = format!(
            "the selected harness must be one that can start sessions, not {}",
            quoted(chosen)
        );
        let mut invalid = Invalid::new("selected_cannot_start", error);
        invalid.chosen = Some(chosen.to_owned());
        return Err(invalid.into());
    }
    // the rows are made again, so they read back in the order given; a harness already kept keeps its id
    let held = ids(transaction)?;
    transaction.execute("DELETE FROM harness_config", [])?;
    let mut insert = transaction.prepare(
        "INSERT INTO harness_config (id, harness, label, sessions, reason, tiers, usage_period, reset_day) \
         VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
    )?;
    for row in &parsed.harnesses {
        let id = held.get(&row.harness).cloned();
        insert.execute((
            id.unwrap_or_else(|| Uuid::now_v7().to_string()),
            &row.harness,
            &row.label,
            row.sessions,
            &row.reason,
            to_text(&row.tiers),
            &row.usage_period,
            row.reset_day,
        ))?;
    }
    Ok(())
}
