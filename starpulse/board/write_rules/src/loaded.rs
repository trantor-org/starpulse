//! The rules the governing policies bind, as the store holds them now.

use std::rc::Rc;

use rusqlite::Connection;
use serde_json::Value;

use crate::guard::Rules;
use crate::refusal::truthy;

/// The rules last loaded, with the enabled adapters and governing policy hashes they came from.
pub type Cache = Option<((Vec<String>, Vec<String>), Rc<Rules>)>;

/// The rules the governing policies bind, parsed and loaded again only when a governing document or an enabled adapter
/// has changed, since a write holds the lock while it asks. Documents that do not load keep the rules loaded before
/// them.
pub fn loaded(db: &Connection, held: &mut Cache) -> rusqlite::Result<Result<Rc<Rules>, String>> {
    let mut enabled =
        db.prepare_cached("SELECT name FROM adapter_config WHERE enabled ORDER BY name")?;
    let enabled = enabled
        .query_map([], |row| row.get::<_, String>(0))?
        .collect::<rusqlite::Result<Vec<_>>>()?;
    // a version's hash names its document, so the documents are read only when a hash changes
    let mut hashes =
        db.prepare_cached("SELECT hash FROM policies WHERE hash IS NOT NULL ORDER BY name")?;
    let hashes = hashes
        .query_map([], |row| row.get::<_, String>(0))?
        .collect::<rusqlite::Result<Vec<_>>>()?;
    let read = (enabled, hashes);
    if let Some((from, rules)) = held
        && *from == read
    {
        return Ok(Ok(Rc::clone(rules)));
    }
    let enabled = &read.0;
    // a version written twice joins twice, maybe spelled differently: one row a policy
    let mut governing = db.prepare_cached(
        "SELECT v.document FROM policies p JOIN policy_versions v \
         ON v.policy_id = p.id AND v.hash = p.hash GROUP BY p.name ORDER BY p.name",
    )?;
    let governing = governing
        .query_map([], |row| row.get::<_, String>(0))?
        .collect::<rusqlite::Result<Vec<_>>>()?;
    let bindings: Vec<Value> = governing
        .iter()
        .filter_map(|text| serde_json::from_str::<Value>(text).ok())
        .filter(|document| {
            let required = document["requires"]
                .as_array()
                .map_or(&[][..], Vec::as_slice);
            truthy(&document["on"])
                && required
                    .iter()
                    .all(|name| enabled.iter().any(|held| name == held.as_str()))
        })
        .filter_map(|document| document["bindings"].as_array().cloned())
        .flatten()
        .collect();
    Ok(match Rules::load(&bindings) {
        Ok(rules) => {
            let rules = Rc::new(rules);
            *held = Some((read, Rc::clone(&rules)));
            Ok(rules)
        }
        Err(refused) => match held {
            Some((from, rules)) => {
                // said once for these documents, not at every judgement of them
                *from = read;
                eprintln!(
                    "starpulse-writer: the written rules do not load, so the ones before stay: {refused}"
                );
                Ok(Rc::clone(rules))
            }
            None => Err(refused),
        },
    })
}
