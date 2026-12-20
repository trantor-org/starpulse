//! `starpulse-writer --judge`: what the writer makes of records handed in whole, or of task writes over a store it only
//! reads, so the parity tests read its verdicts beside Python's.

use std::collections::HashMap;

use rusqlite::{Connection, OpenFlags};
use serde::Deserialize;
use serde_json::{Map, Value, json};

use crate::criteria;
use crate::pattern::Pattern;
use crate::readable;
use crate::rules::{self, Board, Record};
use crate::store;
use crate::task_write::TaskWrite;
use crate::writes::Stop;

#[derive(Deserialize)]
#[serde(untagged)]
enum Request {
    Pattern {
        pattern: String,
        texts: Vec<String>,
    },
    Policy {
        bindings: Vec<Value>,
        cases: Vec<Case>,
        board: Box<Tables>,
    },
    Writes {
        store: String,
        writes: Vec<Judging>,
    },
    Criteria {
        held: Vec<Value>,
        entries: Option<Vec<Value>>,
        ask: Option<Value>,
        answer: Map<String, Value>,
        description: String,
        now: f64,
    },
}

/// A task write, with the lanes its task's standing is asked of.
#[derive(Deserialize)]
struct Judging {
    write: Box<TaskWrite>,
    #[serde(default)]
    lanes: Vec<String>,
}

/// Each write's verdict, what its description breaks, and the standing of the task it leaves in each lane.
fn writes(store: &str, writes: &[Judging]) -> Result<Value, String> {
    let failed = |error: rusqlite::Error| error.to_string();
    let db =
        Connection::open_with_flags(store, OpenFlags::SQLITE_OPEN_READ_ONLY).map_err(failed)?;
    let mut held = None;
    let mut answered = Vec::new();
    for Judging { write, lanes } in writes {
        let rules = store::loaded(&db, &mut held).map_err(failed)??;
        let judged = write.judge(&db, &rules).map_err(|stop| match stop {
            Stop::Malformed(reason) => reason,
            Stop::Invalid(invalid) => invalid.error,
            Stop::Store(error) => error.to_string(),
        })?;
        let board = write.board(&db);
        let mut standing = Map::new();
        for lane in lanes {
            let found = rules.standing(write.config(), &board, &judged.after, lane)?;
            standing.insert(lane.clone(), found.unwrap_or_default());
        }
        let readable = rules.readable(&judged.after)?;
        if let Some(error) = board.failed.into_inner() {
            return Err(failed(error));
        }
        answered.push(json!({
            "verdict": judged.verdict,
            "created": judged.earlier.is_none(),
            "readable": readable,
            "model": judged.after.front.get("model"),
            "effort": judged.after.front.get("effort"),
            "standing": standing,
        }));
    }
    Ok(json!({ "writes": answered }))
}

#[derive(Deserialize)]
struct Case {
    front: Map<String, Value>,
    earlier: Option<Box<Case>>,
}

/// What the store would answer, as tables.
#[derive(Default, Deserialize)]
#[serde(default)]
struct Tables {
    states: HashMap<String, String>,
    keys: HashMap<String, String>,
    archived: Vec<String>,
    holders: Vec<(String, String, Vec<String>)>,
    dependencies: HashMap<String, Vec<String>>,
    matrix: Value,
    links: HashMap<String, Vec<(String, String, i64)>>,
    pulls: HashMap<String, Value>,
    trails: HashMap<String, Vec<Value>>,
}

impl Board for Tables {
    fn state_of(&self, task: &str) -> Option<String> {
        self.states.get(task).cloned()
    }

    fn key_of(&self, name: &str) -> String {
        self.keys
            .get(name)
            .cloned()
            .unwrap_or_else(|| name.trim().to_lowercase())
    }

    fn archived(&self, task: &str) -> bool {
        self.archived.iter().any(|archived| archived == task)
    }

    fn holders(&self, field: &str, value: &str) -> Vec<String> {
        self.holders
            .iter()
            .find(|(held, of, _)| held == field && of == value)
            .map(|(_, _, tasks)| tasks.clone())
            .unwrap_or_default()
    }

    fn dependencies_of(&self, ids: &[String]) -> HashMap<String, Vec<String>> {
        ids.iter()
            .filter_map(|id| Some((id.clone(), self.dependencies.get(id)?.clone())))
            .collect()
    }

    fn matrix(&self) -> &Value {
        &self.matrix
    }

    fn linked(&self, uuid: &str) -> Vec<(String, String, i64)> {
        self.links.get(uuid).cloned().unwrap_or_default()
    }

    fn pull_of(&self, repo: &str, number: i64) -> Option<Value> {
        self.pulls.get(&format!("{repo}#{number}")).cloned()
    }

    fn trail_of(&self, machine: &str, task: &str) -> Vec<Value> {
        self.trails
            .get(&format!("{machine}:{task}"))
            .cloned()
            .unwrap_or_default()
    }
}

/// The answer to one request: each text's matches, each case's verdict under each rule, or why the policy is refused.
pub fn judge(request: &str) -> Result<String, serde_json::Error> {
    let answer = match serde_json::from_str(request)? {
        Request::Pattern { pattern, texts } => {
            let matched = Pattern::new(&pattern).and_then(|pattern| {
                texts
                    .iter()
                    .map(|text| pattern.found(text))
                    .collect::<Result<Vec<_>, _>>()
            });
            match matched {
                Ok(found) => json!({ "matches": found }),
                Err(refused) => json!({ "refused": refused }),
            }
        }
        Request::Policy {
            bindings,
            cases,
            board,
        } => match rules::load(&bindings) {
            Ok(rules) => {
                let verdicts: Vec<Vec<Value>> = cases
                    .iter()
                    .map(|case| {
                        let earlier = case.earlier.as_ref().map(|earlier| Record {
                            front: &earlier.front,
                            body: "",
                            earlier: None,
                        });
                        let record = Record {
                            front: &case.front,
                            body: "",
                            earlier: earlier.as_ref(),
                        };
                        rules
                            .iter()
                            .map(|rule| match rule(&record, board.as_ref()) {
                                Ok(held) => json!(held),
                                Err(error) => json!({ "error": error }),
                            })
                            .collect()
                    })
                    .collect();
                json!({ "verdicts": verdicts })
            }
            Err(refused) => json!({ "refused": refused }),
        },
        Request::Writes {
            store,
            writes: asked,
        } => writes(&store, &asked).unwrap_or_else(|refused| json!({ "refused": refused })),
        Request::Criteria {
            held,
            entries,
            ask,
            answer,
            description,
            now,
        } => {
            let conditions = readable::section_items(&description, "Stop Conditions");
            let written = criteria::written(&held, entries.as_deref(), ask.as_ref(), now);
            let met = criteria::meet_answer(&held, &answer);
            match (written, met) {
                (Ok(written), Ok(met)) => json!({
                    "written": written,
                    "met": met,
                    "stops": criteria::stop_entries(&conditions),
                    "cleared": criteria::cleared_stops(&held),
                    "withdrawn": criteria::withdrawn(&held),
                }),
                (Err(refused), _) | (_, Err(refused)) => json!({ "refused": refused }),
            }
        }
    };
    Ok(answer.to_string())
}
