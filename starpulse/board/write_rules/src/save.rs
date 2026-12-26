//! What the Board's edit (`edit.rs`) asks of the store: the guard's verdict over it, and the columns a move sets.

use std::cell::RefCell;
use std::collections::HashMap;
use std::rc::Rc;

use rusqlite::types::Value as Sql;
use rusqlite::{Connection, OptionalExtension, params_from_iter};
use serde_json::{Map, Value};

use crate::board::{self, Stored};
use crate::create::state_of;
use crate::guard::{Config, Rules, Task};
use crate::loaded::{Cache, loaded};
use crate::refusal::Invalid;
use starpulse_engine::Stop;

pub(crate) fn stale(task: &str, head: i64, stored: Option<i64>) -> Stop {
    let shown = stored.map_or_else(|| "none".to_owned(), |version| version.to_string());
    Stop::Invalid(Invalid::new(
        "stale_version",
        format!("{task} moved from {head} to {shown}"),
    ))
}

/// The warnings of the board's rules on the write that leaves `after` of `earlier`, or why they refuse it.
pub(crate) fn judged(
    db: &Connection,
    cache: &mut Cache,
    (config, ruleless): (&Config, bool),
    (earlier, after): (Option<&Task>, Task),
    (typed, actor): (&Map<String, Value>, &str),
) -> Result<Vec<String>, Stop> {
    let rules = if ruleless {
        Rc::new(Rules::load(&[]).map_err(Stop::Malformed)?)
    } else {
        loaded(db, cache)?.map_err(Stop::Malformed)?
    };
    let conflicts = HashMap::new();
    let board = Stored {
        db,
        config,
        conflicts: &conflicts,
        failed: RefCell::new(None),
    };
    let judged = rules.judge(config, &board, earlier, after, typed, actor);
    if let Some(error) = board.failed.into_inner() {
        return Err(error.into());
    }
    let (verdict, _) = judged.map_err(Stop::Malformed)?;
    if !verdict.ok {
        let mut invalid = Invalid::new("rule_refused", verdict.message);
        invalid.skill = verdict.skill.into();
        invalid.rule = verdict.rule.into();
        return Err(invalid.into());
    }
    Ok(verdict.warnings)
}

/// The id of the milestone `key` names.
pub(crate) fn milestone_id(db: &Connection, key: &str) -> rusqlite::Result<Option<String>> {
    db.prepare_cached("SELECT id FROM milestones WHERE \"key\" = ?1")?
        .query_row([key], |found| found.get(0))
        .optional()
}

/// What a move sets on the row, the role of the lane entered, and whether the move declared that lane's state.
pub(crate) struct Entering {
    pub columns: Vec<(&'static str, Sql)>,
    pub state_id: Option<String>,
    pub role: Option<String>,
    pub declared: bool,
}

/// The move of the task `uuid` into `lane`, spelled `status`, at `at`.
pub(crate) fn entering(
    db: &Connection,
    uuid: &str,
    (lane, status): (&str, &str),
    at: &str,
) -> Result<Entering, Stop> {
    let text = |value: Option<String>| value.map_or(Sql::Null, Sql::Text);
    let (state, declared) = state_of(db, lane, status)?;
    let role = state_role(db, state.as_deref())?;
    // a move into an end keeps the time the task first ended; an archive sets none, and only one from Done keeps it
    let (completed, left): (Option<String>, Option<String>) = db.query_row(
        "SELECT completed_on, (SELECT role FROM machine_states s WHERE s.id = t.state_id) FROM tasks t WHERE id = ?1",
        [uuid],
        |found| Ok((found.get(0)?, found.get(1)?)),
    )?;
    let completed = match role.as_deref() {
        Some("final") => completed.filter(|_| matches!(left.as_deref(), Some("done" | "final"))),
        _ if ends(db, state.as_deref())? => completed.or_else(|| Some(at.to_owned())),
        _ => None,
    };
    let columns = vec![
        ("state_id", text(state.clone())),
        ("entered_on", Sql::Text(at.to_owned())),
        ("completed_on", text(completed)),
    ];
    Ok(Entering {
        columns,
        state_id: state,
        role,
        declared,
    })
}

/// The role the board state of `id` plays, none for a state with none.
pub(crate) fn state_role(db: &Connection, id: Option<&str>) -> rusqlite::Result<Option<String>> {
    Ok(db
        .query_row(
            "SELECT role FROM machine_states WHERE id = ?1",
            [id],
            |found| found.get(0),
        )
        .optional()?
        .flatten())
}

/// Whether the board machine marks the state of `id` as an end, final or resting.
fn ends(db: &Connection, id: Option<&str>) -> rusqlite::Result<bool> {
    db.query_row(
        &format!(
            "SELECT coalesce(?1 IN ({ENDS}), 0)",
            ENDS = board::END_STATE_IDS
        ),
        [id],
        |found| found.get(0),
    )
}

/// Set `columns` on the row of the task `uuid`.
pub(crate) fn update_row(
    db: &Connection,
    uuid: &str,
    columns: Vec<(&str, Sql)>,
) -> rusqlite::Result<()> {
    let set: Vec<String> = columns
        .iter()
        .enumerate()
        .map(|(at, (name, _))| format!("\"{name}\" = ?{}", at + 2))
        .collect();
    let values = std::iter::once(Sql::Text(uuid.to_owned()))
        .chain(columns.into_iter().map(|(_, value)| value));
    db.execute(
        &format!("UPDATE tasks SET {} WHERE id = ?1", set.join(", ")),
        params_from_iter(values),
    )?;
    Ok(())
}
