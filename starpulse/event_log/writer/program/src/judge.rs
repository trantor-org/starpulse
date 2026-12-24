//! `starpulse-writer --judge`: what the writer makes of task writes over a store it only reads, so a test reads its
//! verdicts beside a preview's.

use rusqlite::{Connection, OpenFlags};
use serde::Deserialize;
use serde_json::{Map, Value, json};

use crate::loaded::loaded;
use crate::task_write::TaskWrite;
use crate::writes::Stop;

#[derive(Deserialize)]
struct Request {
    store: String,
    writes: Vec<Judging>,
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
        let rules = loaded(&db, &mut held).map_err(failed)??;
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

/// The answer to one request: each write's verdict, or why its store's policy is refused.
pub fn judge(request: &str) -> Result<String, serde_json::Error> {
    let Request {
        store,
        writes: asked,
    } = serde_json::from_str(request)?;
    let answer = writes(&store, &asked).unwrap_or_else(|refused| json!({ "refused": refused }));
    Ok(answer.to_string())
}
