//! How every device draws the page, one row: what each of its fields may hold.

use serde::{Deserialize, Serialize};
use serde_json::{Map, Value, json};

use crate::quoted;

/// The color packs the page builds in; an imported pack takes the id of its `theme_imported` entry.
pub const BUILTIN_PACKS: [&str; 9] = [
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

const COMFORTABLE: &str = "comfortable";
const COMPACT: &str = "compact";
const MIDNIGHT: &str = "midnight";
const HOURS: &str = "hours";
const OFF: &str = "off";

/// The row, each field as its column holds it.
#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Preferences {
    pub scale: i64,
    pub motion: bool,
    pub opens_on: String,
    pub density: String,
    pub clock: String,
    pub theme_pack: String,
    pub theme_background: String,
    pub theme_imported: Vec<Map<String, Value>>,
    pub starmap_keep: String,
    pub starmap_hours: f64,
    pub kanban_keep: String,
    pub kanban_hours: f64,
}

impl Default for Preferences {
    fn default() -> Self {
        Self {
            scale: 100,
            motion: true,
            opens_on: "star-map".to_owned(),
            density: COMFORTABLE.to_owned(),
            clock: "24".to_owned(),
            theme_pack: "starpulse".to_owned(),
            theme_background: "slate".to_owned(),
            theme_imported: Vec::new(),
            starmap_keep: HOURS.to_owned(),
            starmap_hours: 24.0,
            kanban_keep: HOURS.to_owned(),
            kanban_hours: 24.0,
        }
    }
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

/// Every fault of each field, then, of a row with none, that the theme it chooses exists, each as Pydantic reports it.
#[must_use]
pub fn faults(row: &Preferences) -> Vec<Value> {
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
        &[COMFORTABLE, COMPACT],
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
            &[MIDNIGHT, HOURS, OFF],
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
    faults
}
