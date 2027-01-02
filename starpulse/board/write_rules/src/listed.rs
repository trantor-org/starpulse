//! The documents a task's `references` and `documentation` and a milestone's `adrs` are also kept as: one REFERENCE for
//! each entry that names a path, a URL or a document, and one `other` document for the entries that are plain text.
//!
//! Their rows lie under `docs/listed/` and have no file: a reference holds its target, and the text is read off the
//! parent's lists. Only a write of a list changes them, in its own transaction.

use rusqlite::OptionalExtension;
use serde_json::Value;
use uuid::Uuid;

use starpulse_engine::{Stop, Store, bound};

use crate::pattern::Pattern;

/// The folder of the rows a list keeps.
const LISTED: &str = "docs/listed/";
/// The title of the document that holds a parent's plain entries.
const TEXT_TITLE: &str = "References";
const URL: &str = r"^[A-Za-z][A-Za-z0-9+.\-]*://\S+$";
const TASK_KEY: &str = r"^[A-Za-z]+-\d+(?:\.\d+)*$";
/// One word holding a `/`; or, with an optional line, one ending in a file extension (a dotfile such as `.gitignore`
/// too) or naming a file that has none.
const PATH: &str = concat!(
    r"^(?:[^\s]*/[^\s]*|(?:[^\s]*\.[A-Za-z0-9]{1,16}|\.[A-Za-z][A-Za-z0-9_\-]*",
    r"|(?:[Mm]akefile|GNUmakefile|Dockerfile|Containerfile|[Jj]ustfile|Jenkinsfile|Vagrantfile|Procfile|Gemfile",
    r"|Rakefile|CODEOWNERS|LICENSE|README|CHANGELOG)(?:\.[A-Za-z0-9_\-]+)*)(?::\d+(?:[-:]\d+)*)?)$",
);

/// The task or milestone whose lists are kept, by UUID.
#[derive(Clone, Copy)]
pub enum Parent<'a> {
    Task(&'a str),
    Milestone(&'a str),
}

impl<'a> Parent<'a> {
    fn ids(self) -> (Option<&'a str>, Option<&'a str>) {
        match self {
            Self::Task(id) => (Some(id), None),
            Self::Milestone(id) => (None, Some(id)),
        }
    }
}

/// What one list entry is kept as.
enum Cited {
    /// A reference's target column and value, with its title.
    Target(&'static str, String, String),
    /// A line of the parent's `other` document.
    Text(String),
}

/// A row of the parent that a list may keep or already cite.
struct Held {
    id: String,
    listed: bool,
    reference: bool,
    target: Option<(&'static str, String)>,
}

/// The entries of the parent's lists, in order.
fn entries(db: &dyn Store, parent: Parent) -> Result<Vec<String>, Stop> {
    let (query, id) = match parent {
        Parent::Task(id) => (
            "SELECT \"references\", documentation FROM tasks WHERE id = ?1",
            id,
        ),
        Parent::Milestone(id) => ("SELECT adrs, NULL FROM milestones WHERE id = ?1", id),
    };
    let lists: Option<(Option<String>, Option<String>)> = db
        .query_row(query, bound![id], |row| Ok((row.get(0)?, row.get(1)?)))
        .optional()?;
    let (first, second) = lists.unwrap_or_default();
    Ok([first, second]
        .into_iter()
        .flatten()
        .filter_map(|text| serde_json::from_str::<Vec<Value>>(&text).ok())
        .flatten()
        .filter_map(|entry| entry.as_str().map(|entry| entry.trim().to_owned()))
        .filter(|entry| !entry.is_empty())
        .collect())
}

/// `doc-N` when `text` opens with it, with what follows.
fn numbered(text: &str) -> Option<(&str, &str)> {
    let digits = text.strip_prefix("doc-")?;
    let length = digits.bytes().take_while(u8::is_ascii_digit).count();
    (length > 0).then(|| text.split_at("doc-".len() + length))
}

/// The key of the board doc `entry` names: a bare id, a `doc-N — path` bullet or a path to the doc's file in the board's
/// `docs` or `archive/docs` folder. The same forms `contracts/documents/doc_links.py` reads.
fn doc_key(entry: &str) -> Option<&str> {
    if let Some((key, rest)) = numbered(entry)
        && rest.chars().next().is_none_or(char::is_whitespace)
    {
        return Some(key);
    }
    let mut parts: Vec<&str> = entry
        .split('/')
        .filter(|part| !part.is_empty() && *part != ".")
        .collect();
    let (key, rest) = numbered(parts.pop()?)?;
    if !(rest.is_empty() || rest.starts_with(" - ") || rest.starts_with('.')) {
        return None;
    }
    let under = |folders: &[&str]| {
        folders.ends_with(&["board", "docs"]) || folders.ends_with(&["board", "archive", "docs"])
    };
    let nested = parts.split_last().is_some_and(|(_, above)| under(above));
    (under(&parts) || nested).then_some(key)
}

/// `path` with the spellings that name the same relative file made one: a leading `./`, a `/./`, a `//` and a trailing
/// `/` or `/.`. A `..` stays, as a link may make what it names differ.
fn normalized(path: &str) -> String {
    let mut path = path.to_owned();
    loop {
        let next = path.replace("/./", "/").replace("//", "/");
        let mut next = next.as_str();
        if let Some(rest) = next.strip_prefix("./").filter(|rest| !rest.is_empty()) {
            next = rest;
        }
        let trimmed = next.strip_suffix("/.").or_else(|| next.strip_suffix('/'));
        if let Some(rest) = trimmed.filter(|rest| !rest.is_empty()) {
            next = rest;
        }
        if next == path {
            return path;
        }
        next.clone_into(&mut path);
    }
}

fn matches(pattern: &str, text: &str) -> Result<bool, Stop> {
    Pattern::new(pattern)
        .and_then(|pattern| pattern.is_match(text))
        .map_err(Stop::Malformed)
}

fn cited(db: &dyn Store, entry: &str) -> Result<Cited, Stop> {
    if let Some(key) = doc_key(entry) {
        // an open doc before an archived one that shares its key, and a key before a former id
        let found: Option<String> = db
            .query_row(
                "SELECT id FROM documents WHERE type != 'reference' AND path NOT LIKE 'docs/listed/%' \
                 AND (\"key\" = ?1 OR instr(' ' || coalesce(names, '') || ' ', ' ' || ?1 || ' ') > 0) \
                 ORDER BY \"key\" != ?1, path LIKE 'archive/%', path LIMIT 1",
                bound![key],
                |row| row.get(0),
            )
            .optional()?;
        return Ok(match found {
            Some(id) => Cited::Target("target_document_id", id, key.to_owned()),
            None => Cited::Text(entry.to_owned()),
        });
    }
    if matches(URL, entry)? {
        return Ok(Cited::Target(
            "target_url",
            entry.to_owned(),
            entry.to_owned(),
        ));
    }
    if matches(TASK_KEY, entry)?
        && let Some((label, _)) = entry.rsplit_once('-')
    {
        let known: bool = db.query_row(
            // `m` counts milestone keys, which name no task's page
            "SELECT EXISTS (SELECT 1 FROM task_counters WHERE prefix = lower(?1) AND prefix != 'm')",
            bound![label],
            |row| row.get(0),
        )?;
        if known {
            let page = format!("?view=kanban&task={}", entry.to_uppercase());
            return Ok(Cited::Target("target_url", page.clone(), page));
        }
    }
    if matches(PATH, entry)? {
        let path = normalized(entry);
        return Ok(Cited::Target("target_path", path.clone(), path));
    }
    Ok(Cited::Text(entry.to_owned()))
}

/// The lines of the parent's plain entries, each once.
fn texts(db: &dyn Store, parent: Parent) -> Result<Vec<String>, Stop> {
    let mut texts = Vec::new();
    for entry in entries(db, parent)? {
        if let Cited::Text(text) = cited(db, &entry)?
            && !texts.contains(&text)
        {
            texts.push(text);
        }
    }
    Ok(texts)
}

/// The body of the `other` document `document` a list keeps, empty for any other id.
///
/// # Errors
/// When the store refuses a read.
pub fn body(db: &dyn Store, document: &str) -> Result<String, Stop> {
    let owner: Option<(Option<String>, Option<String>)> = db
        .query_row(
            "SELECT task_id, milestone_id FROM documents WHERE id = ?1 AND type = 'other' \
             AND path LIKE 'docs/listed/%'",
            bound![document],
            |row| Ok((row.get(0)?, row.get(1)?)),
        )
        .optional()?;
    let parent = match &owner {
        Some((Some(task), _)) => Parent::Task(task),
        Some((None, Some(milestone))) => Parent::Milestone(milestone),
        _ => return Ok(String::new()),
    };
    let lines: Vec<String> = texts(db, parent)?
        .iter()
        // a text of several lines stays one list item
        .map(|text| format!("- {}\n", text.replace('\n', "\n  ")))
        .collect();
    Ok(format!("## {TEXT_TITLE}\n\n{}", lines.concat()))
}

fn held(db: &dyn Store, parent: Parent) -> Result<Vec<Held>, Stop> {
    // one owner column, so the read seeks that owner's index on a store with no statistics too
    let (owner, id) = match parent {
        Parent::Task(id) => ("task_id", id),
        Parent::Milestone(id) => ("milestone_id", id),
    };
    Ok(db.query_map(
        &format!(
            "SELECT id, path LIKE 'docs/listed/%', type = 'reference', target_path, target_url, target_document_id \
             FROM documents WHERE {owner} = ?1 AND path LIKE 'docs/%'"
        ),
        bound![id],
        |row| {
            // a reference filed by hand holds its path as it was sent
            let path: Option<String> = row.get(3)?;
            let targets: [(&str, Option<String>); 3] = [
                ("target_path", path.map(|path| normalized(&path))),
                ("target_url", row.get(4)?),
                ("target_document_id", row.get(5)?),
            ];
            Ok(Held {
                id: row.get(0)?,
                listed: row.get(1)?,
                reference: row.get(2)?,
                target: targets
                    .into_iter()
                    .find_map(|(column, value)| Some((column, value?))),
            })
        },
    )?)
}

/// Store one row a list keeps, under the next doc key.
fn insert(
    db: &dyn Store,
    parent: Parent,
    title: &str,
    target: Option<(&str, &str)>,
    by: &str,
) -> Result<(), Stop> {
    let number: i64 = db.query_row(
        "SELECT coalesce(max(CAST(substr(\"key\", 5) AS INTEGER)), 0) + 1 FROM documents",
        bound![],
        |row| row.get(0),
    )?;
    let (task, milestone) = parent.ids();
    let id = Uuid::now_v7().to_string();
    let key = format!("doc-{number}");
    let kind = if target.is_some() {
        "reference"
    } else {
        "other"
    };
    let value = |column: &str| {
        target
            .filter(|(held, _)| *held == column)
            .map(|(_, value)| value.to_owned())
    };
    db.execute(
        "INSERT INTO documents (id, \"key\", path, title, type, names, task_id, milestone_id, created_by, updated_by, \
         target_path, target_url, target_document_id) VALUES (?1, ?2, ?3, ?4, ?5, ?1, ?6, ?7, ?8, ?8, ?9, ?10, ?11)",
        bound![
            id,
            key,
            format!("{LISTED}{key}.md"),
            title,
            kind,
            task.map(str::to_owned),
            milestone.map(str::to_owned),
            by,
            value("target_path"),
            value("target_url"),
            value("target_document_id")
        ],
    )?;
    Ok(())
}

/// Make the rows the parent's lists keep equal what the lists now hold: one reference for each target no open
/// reference of the parent cites already, one `other` document while any entry is plain text, and none for an entry
/// that is gone. Deleting a row deletes no target.
///
/// # Errors
/// When the store refuses a statement.
pub fn restate(db: &dyn Store, parent: Parent, by: &str) -> Result<(), Stop> {
    let mut wanted: Vec<(&str, String, String)> = Vec::new();
    let mut plain = false;
    for entry in entries(db, parent)? {
        match cited(db, &entry)? {
            Cited::Target(column, value, title) => {
                if !wanted.iter().any(|(c, v, _)| (*c, v) == (column, &value)) {
                    wanted.push((column, value, title));
                }
            }
            Cited::Text(_) => plain = true,
        }
    }
    let mut cited_already: Vec<(&str, String)> = Vec::new();
    let mut text_kept = false;
    for row in held(db, parent)? {
        let stays = match &row.target {
            Some((column, value)) => {
                let listed = wanted.iter().any(|(c, v, _)| (c, v) == (column, value));
                if listed || !row.listed {
                    cited_already.push((*column, value.clone()));
                }
                listed || !row.listed
            }
            None if row.listed && !row.reference => {
                text_kept |= plain;
                plain
            }
            None => true,
        };
        if !stays {
            db.execute("DELETE FROM documents WHERE id = ?1", bound![row.id])?;
        }
    }
    for (column, value, title) in &wanted {
        if !cited_already.iter().any(|(c, v)| (c, v) == (column, value)) {
            insert(db, parent, title, Some((column, value)), by)?;
        }
    }
    if plain && !text_kept {
        insert(db, parent, TEXT_TITLE, None, by)?;
    }
    Ok(())
}
