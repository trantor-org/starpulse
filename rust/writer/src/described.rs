//! What the engine makes of machine files, as JSON: `starpulse-writer --machines` answers it, and the test that holds
//! this engine to Python's reads it.

use std::path::PathBuf;

use serde::Deserialize;
use serde_json::{Map, Value, json};

use crate::machine::Machine;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Request {
    file: PathBuf,
    /// The watched facts of each state, which the policy DB holds, never the file.
    waits: Map<String, Value>,
    /// Each a state and the facts to send with every event of the machine.
    probes: Vec<(String, Map<String, Value>)>,
}

fn answer(request: &Request) -> Value {
    let machine = match Machine::load(&request.file) {
        Ok(machine) => machine,
        Err(refused) => return json!({ "refused": refused }),
    };
    let mut events: Vec<&str> = machine
        .states
        .iter()
        .flat_map(|state| &state.transitions)
        .map(|transition| transition.event.as_str())
        .collect();
    events.sort_unstable();
    events.dedup();
    let probed: Vec<Value> = request
        .probes
        .iter()
        .map(|(state, facts)| {
            let sent: Map<String, Value> = events
                .iter()
                .map(|event| {
                    let to = machine.send(state, event, facts).unwrap_or(state);
                    ((*event).to_owned(), json!(to))
                })
                .collect();
            json!({"enabled": machine.enabled_events(state, facts), "sent": sent})
        })
        .collect();
    json!({"tables": &machine, "points": machine.points(&request.waits), "probed": probed})
}

/// The answer to each request of the JSON list `requests`.
pub fn describe(requests: &str) -> serde_json::Result<String> {
    let requests: Vec<Request> = serde_json::from_str(requests)?;
    let answers: Vec<Value> = requests.iter().map(answer).collect();
    serde_json::to_string(&answers)
}
