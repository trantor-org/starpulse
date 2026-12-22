//! How every device draws the page, one row: the twin of `UiPreferences` in `starpulse/contracts/settings.py`.

use rusqlite::{OptionalExtension, Transaction};
use serde::{Deserialize, Serialize};
use serde_json::{Map, Value, json};

use crate::refusal::{Invalid, quoted};
use crate::writes::{Stop, to_text, upsert};

const BUILTIN_PACKS: [&str; 9] = [
    "starpulse",
    "catppuccin",
    "rosepine",
    "gruvbox",
    "solarized",
    "nord",
    "everforest",
    "tokyonight",
    "flexoki",
];
const BUILTIN_BACKGROUNDS: [&str; 1] = ["slate"];

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Preferences {
    scale: i64,
    motion: bool,
    opens_on: String,
    density: String,
    clock: String,
    theme_pack: String,
    theme_background: String,
    theme_imported: Vec<Map<String, Value>>,
    starmap_keep: String,
    starmap_hours: f64,
    kanban_keep: String,
    kanban_hours: f64,
}

impl Default for Preferences {
    fn default() -> Self {
        Self {
            scale: 100,
            motion: true,
            opens_on: "star-map".to_owned(),
            density: "comfortable".to_owned(),
            clock: "24".to_owned(),
            theme_pack: "starpulse".to_owned(),
            theme_background: "slate".to_owned(),
            theme_imported: Vec::new(),
            starmap_keep: "hours".to_owned(),
            starmap_hours: 24.0,
            kanban_keep: "hours".to_owned(),
            kanban_hours: 24.0,
        }
    }
}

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
    judged(&merged)?;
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

fn fault(field: &[&str], message: &str, kind: &str, context: &Value) -> Value {
    json!({"loc": field, "msg": message, "type": kind, "ctx": context})
}

fn one_of(faults: &mut Vec<Value>, field: &str, value: &str, among: &[&str]) {
    if among.contains(&value) {
        return;
    }
    let quoted: Vec<String> = among.iter().map(|each| quoted(each)).collect();
    let (last, first) = quoted.split_last().expect("a choice has values");
    let expected = format!("{} or {last}", first.join(", "));
    faults.push(fault(
        &[field],
        &format!("Input should be {expected}"),
        "literal_error",
        &json!({ "expected": expected }),
    ));
}

/// Every fault of each field, then, of a row with none, that the theme it chooses exists.
fn judged(row: &Preferences) -> Result<(), Invalid> {
    let mut faults = Vec::new();
    if row.scale < 85 {
        let message = "Input should be greater than or equal to 85".to_owned();
        faults.push(fault(
            &["scale"],
            &message,
            "greater_than_equal",
            &json!({"ge": 85}),
        ));
    } else if row.scale > 150 {
        let message = "Input should be less than or equal to 150".to_owned();
        faults.push(fault(
            &["scale"],
            &message,
            "less_than_equal",
            &json!({"le": 150}),
        ));
    } else if row.scale % 5 != 0 {
        let message = "Input should be a multiple of 5".to_owned();
        faults.push(fault(
            &["scale"],
            &message,
            "multiple_of",
            &json!({"multiple_of": 5}),
        ));
    }
    one_of(
        &mut faults,
        "opens_on",
        &row.opens_on,
        &["star-map", "kanban"],
    );
    one_of(
        &mut faults,
        "density",
        &row.density,
        &["comfortable", "compact"],
    );
    one_of(&mut faults, "clock", &row.clock, &["24", "12"]);
    let keeps = [
        ("starmap", &row.starmap_keep, row.starmap_hours),
        ("kanban", &row.kanban_keep, row.kanban_hours),
    ];
    for (view, keep, hours) in keeps {
        one_of(
            &mut faults,
            &format!("{view}_keep"),
            keep,
            &["midnight", "hours", "off"],
        );
        let field = format!("{view}_hours");
        if hours < 1.0 {
            let message = "Input should be greater than or equal to 1".to_owned();
            faults.push(fault(
                &[&field],
                &message,
                "greater_than_equal",
                &json!({"ge": 1}),
            ));
        } else if hours > 720.0 {
            let message = "Input should be less than or equal to 720".to_owned();
            faults.push(fault(
                &[&field],
                &message,
                "less_than_equal",
                &json!({"le": 720}),
            ));
        }
    }
    if faults.is_empty() {
        let imported = |part: &str| {
            row.theme_imported
                .iter()
                .filter(move |each| each.contains_key(part))
                .filter_map(|each| each.get("id").and_then(Value::as_str))
                .collect::<Vec<_>>()
        };
        let chosen = [
            (
                "theme_pack",
                "pack",
                &row.theme_pack,
                &BUILTIN_PACKS[..],
                "pack",
            ),
            (
                "theme_background",
                "n",
                &row.theme_background,
                &BUILTIN_BACKGROUNDS[..],
                "background",
            ),
        ];
        for (field, part, id, built_in, noun) in chosen {
            if !built_in.contains(&id.as_str()) && !imported(part).contains(&id.as_str()) {
                let error = format!(
                    "{field} must be a built-in {noun} or an imported one; got {}",
                    quoted(id)
                );
                faults.push(fault(
                    &[],
                    &format!("Value error, {error}"),
                    "value_error",
                    &json!({ "error": error }),
                ));
                break;
            }
        }
    }
    if faults.is_empty() {
        return Ok(());
    }
    let message = faults[0]["msg"].as_str().unwrap_or_default().to_owned();
    let mut invalid = Invalid::new("invalid_body", message);
    invalid.faults = faults;
    Err(invalid)
}
