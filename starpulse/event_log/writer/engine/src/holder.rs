//! Who holds a task, as the session rows record it. The Board claims a task and Sessions marks one with the same
//! statements, each on its caller's `SessionStore`.

use crate::values::session_state::{ENDED, WORKING};
use crate::{Stop, Value};
use rusqlite::{OptionalExtension, Transaction, params_from_iter};
use uuid::Uuid;

/// The caller's connection: inside its transaction, or one that commits each statement.
pub trait SessionStore {
    type Error: From<Stop>;

    /// Run `sql` with `params` bound to `?1` onwards: the rows it changed.
    ///
    /// # Errors
    /// When the connection cannot run it.
    fn run(&self, sql: &str, params: &[Value]) -> Result<usize, Self::Error>;

    /// The first column of the first row `sql` reads, None for no row or a null.
    ///
    /// # Errors
    /// When the connection cannot read it.
    fn text(&self, sql: &str, params: &[Value]) -> Result<Option<String>, Self::Error>;
}

impl SessionStore for Transaction<'_> {
    type Error = Stop;

    fn run(&self, sql: &str, params: &[Value]) -> Result<usize, Stop> {
        Ok(self
            .prepare_cached(sql)?
            .execute(params_from_iter(params))?)
    }

    fn text(&self, sql: &str, params: &[Value]) -> Result<Option<String>, Stop> {
        let mut statement = self.prepare_cached(sql)?;
        let found = statement.query_row(params_from_iter(params), |row| row.get(0));
        Ok(found.optional()?.flatten())
    }
}

/// The session the task of `t`, the tasks table, records as its holder: the one whose row its last claim marked, "" with
/// none. A dispatch's row is live before its claim.
pub const CLAIMED: &str = "coalesce((SELECT c.session FROM session_tasks c \
     WHERE c.task_id = t.id AND c.claimed_on IS NOT NULL), '')";

/// The SQL of the session holding the task of the `tasks` row `t`: its live session row's, empty with none. Every read
/// shows it, and an agent session's write is judged against it.
#[must_use]
pub fn holder_sql() -> String {
    format!(
        "coalesce((SELECT h.session FROM session_tasks h \
         WHERE h.task_id = t.id AND h.state <> '{ENDED}'), '')"
    )
}

/// The SQL of the key of another task whose row names the session `?2`, when no row of the task `?1` does.
pub const HELD_ELSEWHERE: &str = "SELECT coalesce((SELECT key FROM tasks WHERE id = s.task_id), s.task_id) FROM session_tasks s \
     WHERE (s.session = ?2 OR (s.harness_ids IS NOT NULL AND EXISTS (SELECT 1 FROM json_each(s.harness_ids) \
     WHERE value = ?2))) AND NOT EXISTS (SELECT 1 FROM session_tasks o WHERE o.task_id = ?1 AND (o.session = ?2 \
     OR (o.harness_ids IS NOT NULL AND EXISTS (SELECT 1 FROM json_each(o.harness_ids) WHERE value = ?2))))";

/// The store's clock, as a session row keeps a time.
pub const NOW: &str = "strftime('%Y-%m-%d %H:%M:%f', 'now') || '000'";

/// The SQL of the end time of a session row of the task `?1` ending at the time `at`: `at`, or a millisecond after the
/// task's latest end when that is not earlier, so the order of the ends never rests on the clock having moved.
#[must_use]
pub fn end_sql(at: &str) -> String {
    end_after_sql(at, "e.task_id = ?1")
}

/// `end_sql` with the task's rows named by `ends`, a condition on the session row `e`.
#[must_use]
pub fn end_after_sql(at: &str, ends: &str) -> String {
    format!(
        "max({at}, coalesce((SELECT strftime('%Y-%m-%d %H:%M:%f', max(e.ended_on), '+0.001 seconds') || '000' \
         FROM session_tasks e WHERE {ends}), ''))"
    )
}

fn text(value: &str) -> Value {
    Value::Text(value.to_owned())
}

/// The UUID the task `key` names, the key itself for one no row holds.
///
/// # Errors
/// When the caller's store cannot read it.
pub fn uuid_of<S: SessionStore>(store: &S, key: &str) -> Result<String, S::Error> {
    let found = store.text("SELECT id FROM tasks WHERE key = ?1", &[text(key)])?;
    Ok(found.unwrap_or_else(|| key.to_owned()))
}

/// Record the claim of `task` (its key or UUID) by `session` on the session rows, or with "" its release: the
/// session's row becomes the task's one live row, one made for a session that has none. A session another task's row
/// names takes no second task: that task's key is answered and nothing is written.
///
/// # Errors
/// When the caller's store cannot run a statement.
pub fn hold<S: SessionStore>(
    store: &S,
    task: &str,
    session: &str,
) -> Result<Option<String>, S::Error> {
    let id = uuid_of(store, task)?;
    let uuid = Value::Text(id.clone());
    if session.is_empty() {
        // the claimed row ends with its claim; a dispatch's row not yet claimed stands
        store.run(
            &format!(
                "UPDATE session_tasks SET state = '{ENDED}', \
                 ended_on = coalesce(ended_on, {end}) \
                 WHERE task_id = ?1 AND claimed_on IS NOT NULL AND state <> '{ENDED}'",
                end = end_sql(NOW)
            ),
            std::slice::from_ref(&uuid),
        )?;
        store.run(
            "UPDATE session_tasks SET claimed_on = NULL WHERE task_id = ?1 AND claimed_on IS NOT NULL",
            &[uuid],
        )?;
        return Ok(None);
    }
    if let Some(other) = store.text(HELD_ELSEWHERE, &[text(&id), text(session)])? {
        return Ok(Some(other));
    }
    let own = store.text(
        "SELECT id FROM session_tasks WHERE task_id = ?1 AND (session = ?2 OR (harness_ids IS NOT NULL \
         AND EXISTS (SELECT 1 FROM json_each(harness_ids) WHERE value = ?2))) ORDER BY session = ?2 DESC LIMIT 1",
        &[uuid.clone(), text(session)],
    )?;
    // the others end and lose their claim first: a task has at most one live row and one claimed row
    store.run(
        "UPDATE session_tasks SET claimed_on = NULL WHERE task_id = ?1 AND claimed_on IS NOT NULL AND id IS NOT ?2",
        &[uuid.clone(), own.clone().into()],
    )?;
    store.run(
        &format!(
            "UPDATE session_tasks SET state = '{ENDED}', \
             ended_on = coalesce(ended_on, {end}) \
             WHERE task_id = ?1 AND state <> '{ENDED}' AND id IS NOT ?2",
            end = end_sql(NOW)
        ),
        &[uuid.clone(), own.clone().into()],
    )?;
    if let Some(row) = own {
        store.run(
            &format!("UPDATE session_tasks SET state = '{WORKING}', ended_on = NULL WHERE id = ?1 AND state = '{ENDED}'"),
            &[Value::Text(row.clone())],
        )?;
        store.run(
            &format!(
                "UPDATE session_tasks SET claimed_on = coalesce(claimed_on, {NOW}) WHERE id = ?1"
            ),
            &[Value::Text(row)],
        )?;
    } else {
        store.run(
            &format!(
                "INSERT INTO session_tasks (id, harness, session, task_id, at, state, claimed_on) \
                 VALUES (?1, 'claude-code', ?2, ?3, {NOW}, '{WORKING}', {NOW})"
            ),
            &[Value::Text(Uuid::now_v7().to_string()), text(session), uuid],
        )?;
    }
    Ok(None)
}
