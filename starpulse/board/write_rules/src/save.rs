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
use starpulse_engine::{Stop, Store, bound, machine_id};
use starpulse_machine::form;

/// Refuse a write whose kind, type and description were checked against another `revision` of the validation profile
/// than the store holds now, 0 while it holds none.
pub(crate) fn same_profile(db: &dyn Store, revision: i64) -> Result<(), Stop> {
    let held: i64 = db
        .query_row("SELECT revision FROM validation_profile", bound![], |row| {
            row.get(0)
        })
        .optional()?
        .unwrap_or(0);
    if held == revision {
        return Ok(());
    }
    Err(Stop::Invalid(Invalid::new(
        "profile_moved",
        format!("the validation profile moved from revision {revision} to {held}"),
    )))
}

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

/// What a move sets on the row, and whether it declared the state of the lane entered.
pub(crate) struct Entering {
    pub columns: Vec<(&'static str, Sql)>,
    pub state_id: Option<String>,
    pub declared: bool,
}

/// The move of the task `uuid` into `lane`, spelled `status`, at `at`; `left_done` says it leaves Done or the final lane.
pub(crate) fn entering(
    db: &Connection,
    uuid: &str,
    (lane, status): (&str, &str),
    left_done: bool,
    at: &str,
) -> Result<Entering, Stop> {
    let text = |value: Option<String>| value.map_or(Sql::Null, Sql::Text);
    let (state, declared) = state_of(db, lane, status)?;
    let role = state_role(db, state.as_deref())?;
    // a move into an end keeps the time the task first ended; an archive sets none, and only one from Done keeps it
    let completed: Option<String> = db.query_row(
        "SELECT completed_on FROM tasks WHERE id = ?1",
        [uuid],
        |found| found.get(0),
    )?;
    let completed = match role.as_deref() {
        Some(starpulse_contracts::role!(final)) => completed.filter(|_| left_done),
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
        declared,
    })
}

/// `name` as the board machine declares it: a key, label or alias that differs only in case or punctuation, else itself.
/// The read model's fold spells a lane by the same rule (`StateIndex.spelling_of`).
pub(crate) fn spelling_of(db: &Connection, name: &str) -> rusqlite::Result<String> {
    let mut declared = db.prepare_cached(
        "SELECT name FROM ( \
           SELECT 0 AS kind, \"key\" AS place, \"key\" AS name FROM machine_states WHERE machine_id = ?1 \
           UNION ALL SELECT 1, \"key\", label FROM machine_states WHERE machine_id = ?1 \
           UNION ALL SELECT 2, a.id, a.value FROM machine_active m \
             JOIN machine_versions v ON v.id = m.machine_version_id, \
             json_each(v.document, '$.states') s, json_each(s.value, '$.aliases') a WHERE m.machine_id = ?1 \
         ) ORDER BY kind, place",
    )?;
    let declared = declared
        .query_map([machine_id(db, "board")?], |row| row.get::<_, String>(0))?
        .collect::<rusqlite::Result<Vec<_>>>()?;
    let (cased, formed) = (name.to_lowercase(), form(name));
    let found = declared
        .iter()
        .find(|each| *each == name)
        .or_else(|| declared.iter().find(|each| each.to_lowercase() == cased))
        .or_else(|| declared.iter().find(|each| form(each) == formed));
    Ok(found.map_or(name, String::as_str).to_owned())
}

/// The role the board state of `id` plays, none for a state with none.
fn state_role(db: &Connection, id: Option<&str>) -> rusqlite::Result<Option<String>> {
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

/// Move the board row of the task `uuid` into `state`, none dropping it, entered when its row says. Call it once the
/// row is written: a milestone the move closes is dated by the row's `updated_on`.
pub(crate) fn place(db: &dyn Store, uuid: &str, state: Sql) -> rusqlite::Result<()> {
    db.execute(
        "INSERT INTO task_lanes (task_id, state_id, entered_on) \
         SELECT id, ?2, entered_on FROM tasks WHERE id = ?1",
        &[Sql::Text(uuid.to_owned()), state],
    )?;
    Ok(())
}

/// Set `columns` on the row of the task `uuid`, `state_id` on its board row.
pub(crate) fn update_row(
    db: &Connection,
    uuid: &str,
    mut columns: Vec<(&str, Sql)>,
) -> rusqlite::Result<()> {
    // a restore enters two lanes in one write, and the task stands in the last
    let lane = columns.iter().rfind(|(name, _)| *name == "state_id");
    let lane = lane.map(|(_, state)| state.clone());
    columns.retain(|(name, _)| *name != "state_id");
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
    if let Some(state) = lane {
        place(db, uuid, state)?;
    }
    Ok(())
}
