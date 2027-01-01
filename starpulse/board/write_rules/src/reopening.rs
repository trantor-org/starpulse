//! A reopen of a Done task, judged and planned over the task as it stands, so its caller reads none of it first. The
//! caller sends what the request and the board declare; what turns on the task is decided here. A refusal is
//! `{refused, ...}`, in the fields the caller's error takes.

use serde::Deserialize;
use serde_json::{Value, json};
use starpulse_engine::pull_values::link_role;
use starpulse_engine::{Store, bound};

use crate::board;

#[derive(Clone, Default, Deserialize)]
#[serde(default, deny_unknown_fields)]
pub struct Reopening {
    /// The etag the request was read at, none for a reopen that compares none.
    etag: Option<String>,
    /// Whether the writer is a session, and what it sends in place of this edit, empty where it has nothing to send.
    asks: bool,
    request: String,
    /// Whether the request also takes the task off the archive, and whether it changes anything a reopen may not.
    unarchive: bool,
    others: bool,
    /// The keys of the lanes a reopen lands in, none for a role the board draws no lane for.
    working: Option<String>,
    ready: Option<String>,
}

/// The task a reopen is planned over.
pub(crate) struct Standing<'a> {
    pub(crate) state: &'a str,
    pub(crate) label: &'a str,
    pub(crate) archived: bool,
}

/// The lane a reopen lands in.
pub(crate) struct Landing<'a> {
    pub(crate) lane: &'a str,
    pub(crate) working: bool,
}

impl Reopening {
    /// Why the request alone is refused, over the `etag` the task now holds.
    pub(crate) fn refused(&self, etag: Option<&str>) -> Option<Value> {
        if self.etag.is_some() && self.etag.as_deref() != etag {
            return Some(json!({ "refused": "stale_etag" }));
        }
        if self.asks && !self.request.is_empty() {
            return Some(
                json!({ "refused": "reopen_asked", "request": self.request, "unarchive": self.unarchive }),
            );
        }
        self.others
            .then(|| json!({ "refused": "reopen_with_others" }))
    }

    /// The lane the reopen of `held` lands in, `done` the board's done lane and `pulls` the state of each pull request
    /// that is the task's work: Ready while one is open, else the working lane.
    ///
    /// # Errors
    ///
    /// The refusal of a task that does not reopen: its work shipped, or it is not a Done task a write may take.
    pub(crate) fn planned(
        &self,
        held: Option<&Standing>,
        done: Option<&str>,
        pulls: &[String],
    ) -> Result<Landing<'_>, Value> {
        if pulls.iter().any(|state| state == "MERGED") {
            return Err(json!({ "refused": "work_shipped" }));
        }
        let rests = held.is_some_and(|held| done == Some(held.state));
        let Some(held) = held.filter(|held| !held.archived || rests) else {
            let archived = held.is_some();
            return Err(json!({ "refused": "reopen_unwritable", "archived": archived }));
        };
        if !rests {
            return Err(json!({ "refused": "reopen_not_done", "status": held.label }));
        }
        let open = pulls.iter().any(|state| state == "OPEN");
        let lane = if open { &self.ready } else { &self.working };
        Ok(Landing {
            lane: lane.as_deref().unwrap_or_default(),
            working: !open,
        })
    }
}

/// The state of each pull request that is the work of the task `uuid`, as `Reads::work_pulls` counts them, and that the
/// store holds: each it delivers, else, where `merges` says a policy holds it for its merge, each it cites as its own.
pub(crate) fn pull_states(
    db: &dyn Store,
    uuid: &str,
    merges: bool,
) -> rusqlite::Result<Vec<String>> {
    let mut linked = board::linked(db, uuid)?;
    let delivers = linked
        .iter()
        .any(|(role, _, _)| role == link_role::DELIVERS);
    linked.retain(|(role, _, _)| {
        role == link_role::DELIVERS || (merges && !delivers && role == link_role::CITES)
    });
    let mut states = Vec::new();
    for (_, repo, number) in linked {
        let query = "SELECT state FROM pull_requests WHERE repo = ?1 AND number = ?2";
        states.extend(db.query_map(query, bound![repo, number], |row| row.get::<String>(0))?);
    }
    Ok(states)
}
