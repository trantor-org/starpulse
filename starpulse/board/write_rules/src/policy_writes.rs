//! The writes of a named policy the API asks for: what each may not do is judged and the policy stored in the one
//! transaction, so nothing is read ahead of it.

use std::fmt::Write;

use serde::Deserialize;
use serde_json::{Map, Value, json};
use sha2::{Digest, Sha256};
use starpulse_engine::{Stop, Store, bound};

use crate::policies::{PutPolicy, RetirePolicy};
use crate::policy_checks::{Declared, Halt, checked, malformed};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct WritePolicy {
    act: Act,
    /// The policy to store, as it is stored; for an edit not yet judged, the fields the request gives.
    #[serde(default)]
    document: Map<String, Value>,
    #[serde(default)]
    report_overlaps: bool,
    #[serde(default)]
    declared: Declared,
    by: String,
}

#[derive(Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
enum Act {
    /// Make the document the policy `name`, whether or not there is one.
    Put {
        name: String,
    },
    Create,
    /// Write fields over the policy `of` names, by name or id. An edit and a restore keep fields an earlier version
    /// wrote, which only the caller's model can judge. Without `judged` nothing is written and the answer is the policy
    /// the write would make; with it, the version that answer was made over, the document is that policy as judged.
    Edit {
        of: String,
        etag: Option<String>,
        judged: Option<String>,
    },
    Restore {
        of: String,
        judged: Option<String>,
    },
    Archive {
        of: String,
        reason: Option<String>,
    },
}

/// A policy as the store holds it: its governing version, or its last where it is archived. Its document is parsed only
/// where a write reads it.
#[derive(Clone)]
struct Held {
    id: String,
    name: String,
    hash: String,
    document: String,
    archived: bool,
}

impl Held {
    /// The policy as writing `given` over it would leave it, and the version that is made over. Nothing is written.
    fn under(&self, given: &Map<String, Value>) -> Result<Value, Halt> {
        let mut document = self.read()?;
        if let Value::Object(fields) = &mut document {
            fields.extend(given.clone());
        }
        Ok(json!({"document": document, "version": self.hash}))
    }

    fn read(&self) -> Result<Value, Halt> {
        serde_json::from_str(&self.document).map_err(malformed)
    }

    /// The policy's name, where the version the caller's model `judged` is still the one it holds.
    fn still(self, judged: &str) -> Result<String, Halt> {
        if self.hash == judged {
            Ok(self.name)
        } else {
            Err(stale(&self.name))
        }
    }
}

fn governing(db: &dyn Store) -> Result<Vec<Held>, Halt> {
    Ok(db.query_map(
        "SELECT p.id, p.name, p.hash, v.document FROM policies p JOIN policy_versions v ON v.id = \
         (SELECT w.id FROM policy_versions w WHERE w.hash = p.hash AND w.policy_id = p.id LIMIT 1) ORDER BY p.name",
        bound![],
        |row| {
            Ok(Held {
                id: row.get(0)?,
                name: row.get(1)?,
                hash: row.get(2)?,
                document: row.get(3)?,
                archived: false,
            })
        },
    )?)
}

/// The policy `of` names by name or id, a governing one before an archived one.
fn found(db: &dyn Store, governing: &[Held], of: &str) -> Result<Held, Halt> {
    if let Some(held) = governing
        .iter()
        .find(|each| each.name == of || each.id == of)
    {
        return Ok(held.clone());
    }
    // ids are UUIDv7s, so the last write comes first
    let rows = db.query_map(
        "SELECT p.id, p.name, v.hash, v.document FROM policies p JOIN policy_versions v ON v.policy_id = p.id \
         WHERE p.hash IS NULL AND (p.name = ?1 OR p.id = ?1) ORDER BY p.name, v.id DESC LIMIT 1",
        bound![of],
        |row| {
            Ok(Held {
                id: row.get(0)?,
                name: row.get(1)?,
                hash: row.get(2)?,
                document: row.get(3)?,
                archived: true,
            })
        },
    )?;
    rows.into_iter().next().ok_or_else(|| not_here(of))
}

fn not_here(of: &str) -> Halt {
    Halt::Refused(json!({"code": "not_here", "noun": "policy", "ref": of}))
}

fn conflict(error: &str) -> Halt {
    Halt::Refused(json!({"code": "conflict", "error": error}))
}

fn stale(name: &str) -> Halt {
    Halt::Refused(json!({"code": "stale_edit", "ident": name, "stale": ["etag"], "current": {}}))
}

/// `value` as the text a version's hash is taken of: keys sorted, no spaces, and every character beyond ASCII and
/// every number spelled as Python's `json.dumps` spells them.
fn canonical(value: &Value, to: &mut String) {
    match value {
        Value::Number(number) if number.is_f64() => {
            spelled_float(number.as_f64().unwrap_or_default(), to);
        }
        Value::String(text) => quoted(text, to),
        Value::Array(items) => {
            to.push('[');
            for (place, item) in items.iter().enumerate() {
                if place > 0 {
                    to.push(',');
                }
                canonical(item, to);
            }
            to.push(']');
        }
        Value::Object(entries) => {
            let mut sorted: Vec<_> = entries.iter().collect();
            sorted.sort_unstable_by_key(|(key, _)| *key);
            to.push('{');
            for (place, (key, item)) in sorted.into_iter().enumerate() {
                if place > 0 {
                    to.push(',');
                }
                quoted(key, to);
                to.push(':');
                canonical(item, to);
            }
            to.push('}');
        }
        scalar => to.push_str(&scalar.to_string()),
    }
}

fn spelled_float(number: f64, to: &mut String) {
    let short = format!("{number:e}");
    let (mantissa, exponent) = short.split_once('e').expect("an exponent is written");
    let exponent: i32 = exponent.parse().expect("an exponent is a number");
    if (-4..16).contains(&exponent) {
        let plain = number.to_string();
        let point = if plain.contains('.') { "" } else { ".0" };
        write!(to, "{plain}{point}")
    } else {
        let sign = if exponent < 0 { '-' } else { '+' };
        write!(to, "{mantissa}e{sign}{:02}", exponent.unsigned_abs())
    }
    .expect("a String takes any text");
}

fn quoted(text: &str, to: &mut String) {
    to.push('"');
    for letter in text.chars() {
        match letter {
            '"' => to.push_str("\\\""),
            '\\' => to.push_str("\\\\"),
            '\n' => to.push_str("\\n"),
            '\r' => to.push_str("\\r"),
            '\t' => to.push_str("\\t"),
            '\u{8}' => to.push_str("\\b"),
            '\u{c}' => to.push_str("\\f"),
            ' '..='~' => to.push(letter),
            _ => {
                for unit in letter.encode_utf16(&mut [0; 2]) {
                    write!(to, "\\u{unit:04x}").expect("a String takes any text");
                }
            }
        }
    }
    to.push('"');
}

fn digest(document: &Value) -> String {
    let mut text = String::new();
    canonical(document, &mut text);
    let mut hex = String::new();
    for byte in Sha256::digest(text.as_bytes()) {
        write!(hex, "{byte:02x}").expect("a String takes any text");
    }
    hex
}

impl WritePolicy {
    /// Make the write, answering the policy's `name`, `id`, `version` and the `overlaps` it was let keep, or under
    /// `refused` why nothing was written.
    ///
    /// # Errors
    /// When the store refuses a statement.
    pub fn apply(&self, db: &dyn Store) -> Result<Value, Stop> {
        match self.made(db) {
            Ok(made) => Ok(made),
            Err(Halt::Refused(refused)) => Ok(json!({"refused": refused})),
            Err(Halt::Stop(stop)) => Err(stop),
        }
    }

    fn made(&self, db: &dyn Store) -> Result<Value, Halt> {
        let held = governing(db)?;
        let (name, document) = match &self.act {
            Act::Put { name } => (name.clone(), self.document.clone()),
            Act::Create => {
                let name = self
                    .document
                    .get("name")
                    .and_then(Value::as_str)
                    .unwrap_or_default();
                if held.iter().any(|each| each.name == name) {
                    return Err(conflict(&format!("a policy named {name} already exists")));
                }
                (name.to_owned(), self.document.clone())
            }
            Act::Edit { of, etag, judged } => {
                let found = found(db, &held, of)?;
                if found.archived {
                    return Err(not_here(of));
                }
                if etag.as_ref().is_some_and(|etag| *etag != found.hash) {
                    return Err(stale(&found.name));
                }
                match judged {
                    Some(judged) => (found.still(judged)?, self.document.clone()),
                    None => return found.under(&self.document),
                }
            }
            Act::Restore { of, judged } => {
                let found = found(db, &held, of)?;
                if !found.archived {
                    return Err(conflict(&format!("{} is not archived", found.name)));
                }
                match judged {
                    Some(judged) => (found.still(judged)?, self.document.clone()),
                    None => return found.under(&Map::new()),
                }
            }
            Act::Archive { of, reason } => return self.archived(db, &held, of, reason.as_deref()),
        };
        let others = held.iter().map(Held::read).collect::<Result<Vec<_>, _>>()?;
        self.stored(db, &name, Value::Object(document), &others)
    }

    /// Judge `document` as the policy `name` beside the `others` that govern, and keep it as a version.
    fn stored(
        &self,
        db: &dyn Store,
        name: &str,
        document: Value,
        others: &[Value],
    ) -> Result<Value, Halt> {
        if document["name"] != name {
            return Err(Halt::Refused(json!({
                "code": "policy_name_mismatch", "named": document["name"], "path": name,
            })));
        }
        let others: Vec<&Value> = others.iter().collect();
        let passed = checked(
            db,
            name,
            &document,
            &others,
            &self.declared,
            self.report_overlaps,
        )?;
        let version = digest(&document);
        let id = PutPolicy {
            document,
            digest: version.clone(),
            states: passed.states,
            by: self.by.clone(),
        }
        .apply(db)?;
        Ok(json!({"name": name, "id": id, "version": version, "overlaps": passed.overlaps}))
    }

    fn archived(
        &self,
        db: &dyn Store,
        held: &[Held],
        of: &str,
        reason: Option<&str>,
    ) -> Result<Value, Halt> {
        let found = found(db, held, of)?;
        if found.archived {
            return Err(not_here(&found.name));
        }
        RetirePolicy {
            policy: found.name.clone(),
            by: self.by.clone(),
            reason: reason.map(str::to_owned),
        }
        .apply(db)?;
        Ok(json!({"name": found.name}))
    }
}
