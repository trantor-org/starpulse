//! The adapter rows and the rules of each kind's settings: the twins of `starpulse/intake/catalog.py`,
//! `contracts/github_config.py` and `harness/model/claude_code_config.py`.

use rusqlite::{OptionalExtension, Transaction};
use serde_json::{Map, Value};

use crate::refusal::Invalid;
use crate::writes::{Stop, from_text, to_text, upsert};

const GITHUB_KEYS: [&str; 9] = [
    "external_consumers",
    "head_checks",
    "host",
    "max_body_bytes",
    "organisation",
    "port",
    "reconcile_token_env",
    "repositories",
    "secret_env",
];
const CLAUDE_CODE_KEYS: [&str; 6] = ["branch", "host", "key", "key_format", "port", "redactor"];

type Settings = Map<String, Value>;

/// Keep `enabled` and `settings` (the kept ones when `None`) as `adapter`'s row, if its kind can run them.
/// `unreadable` is what the caller found wrong in them that only Python can tell, such as a pattern its `re` refuses.
pub(crate) fn put(
    transaction: &Transaction,
    adapter: &str,
    enabled: bool,
    settings: Option<&Settings>,
    unreadable: &str,
    updated_on: &str,
) -> Result<(), Stop> {
    let judge: fn(&Settings) -> Result<(), String> = match adapter {
        "github" => github,
        "claude_code" => claude_code,
        "job" | "deploy" => no_settings,
        _ => {
            return Err(
                Invalid::new("unknown_adapter", format!("no adapter is called {adapter}")).into(),
            );
        }
    };
    let settings = match settings {
        Some(settings) => settings.clone(),
        None => transaction
            .query_row(
                "SELECT settings FROM adapter_config WHERE name = ?",
                [adapter],
                |row| row.get::<_, String>(0),
            )
            .optional()?
            .map(|kept| from_text(0, &kept))
            .transpose()?
            .unwrap_or_default(),
    };
    judge(&settings).map_err(Invalid::adapter)?;
    if !unreadable.is_empty() {
        return Err(Invalid::adapter(unreadable.to_owned()).into());
    }
    Ok(upsert(
        transaction,
        "adapter_config",
        "name",
        &adapter,
        &[
            ("enabled", &enabled),
            ("settings", &to_text(&settings)),
            ("updated_on", &updated_on),
        ],
    )?)
}

fn unknown_keys<'a>(settings: &'a Settings, known: &[&str]) -> Option<Vec<&'a str>> {
    let mut unknown: Vec<&str> = settings
        .keys()
        .map(String::as_str)
        .filter(|key| !known.contains(key))
        .collect();
    unknown.sort_unstable();
    (!unknown.is_empty()).then_some(unknown)
}

fn no_settings(settings: &Settings) -> Result<(), String> {
    match unknown_keys(settings, &[]) {
        None => Ok(()),
        Some(unknown) => Err(format!(
            "unknown key(s) {}; this adapter takes no settings",
            unknown.join(", ")
        )),
    }
}

fn known_keys(kind: &str, settings: &Settings, known: &[&str]) -> Result<(), String> {
    match unknown_keys(settings, known) {
        None => Ok(()),
        Some(unknown) => Err(format!(
            "{kind}: unknown key(s) {}; known: {}",
            unknown.join(", "),
            known.join(", ")
        )),
    }
}

fn non_empty(value: &Value) -> Option<&str> {
    value.as_str().filter(|text| !text.is_empty())
}

/// `key`'s text, `None` when it is left out or null.
fn text<'a>(kind: &str, settings: &'a Settings, key: &str) -> Result<Option<&'a str>, String> {
    match settings.get(key) {
        None | Some(Value::Null) => Ok(None),
        Some(value) => non_empty(value)
            .map(Some)
            .ok_or_else(|| format!("{kind}: {key} must be a non-empty string")),
    }
}

/// An environment variable's name: a value that cannot be one is refused unread.
fn variable<'a>(settings: &'a Settings, key: &str) -> Result<Option<&'a str>, String> {
    let name = text("github", settings, key)?;
    let named = |name: &str| {
        name.bytes().enumerate().all(|(at, byte)| {
            byte.is_ascii_alphabetic() || byte == b'_' || (at > 0 && byte.is_ascii_digit())
        })
    };
    if name.is_some_and(|name| !named(name)) {
        return Err(format!(
            "github: {key} must be the name of an environment variable, not its value"
        ));
    }
    Ok(name)
}

fn whole(settings: &Settings, key: &str, upper: Option<u64>) -> Result<(), String> {
    let Some(value) = settings.get(key) else {
        return Ok(());
    };
    let within = |value: u64| value >= 1 && upper.is_none_or(|upper| value <= upper);
    if value.as_u64().is_some_and(within) {
        return Ok(());
    }
    let bound = upper.map_or("1 or more".to_owned(), |upper| format!("1 to {upper}"));
    Err(format!("github: {key} must be a whole number from {bound}"))
}

/// Whether `key` is left out or a list each of whose entries `takes`.
fn list(settings: &Settings, key: &str, takes: impl Fn(&Value) -> bool) -> bool {
    settings.get(key).is_none_or(|listed| {
        listed
            .as_array()
            .is_some_and(|entries| entries.iter().all(takes))
    })
}

fn repository(entry: &Value) -> bool {
    entry.as_str().is_some_and(|name| {
        name.split_once('/').is_some_and(|(owner, repo)| {
            !owner.is_empty() && !repo.is_empty() && !repo.contains('/')
        })
    })
}

fn consumer(entry: &Value) -> bool {
    entry.as_str().is_some_and(|name| {
        name.starts_with(|first: char| first.is_ascii_lowercase())
            && name
                .chars()
                .all(|each| each.is_ascii_lowercase() || each.is_ascii_digit() || each == '-')
    })
}

fn head_check(entry: &Value) -> bool {
    entry.as_object().is_some_and(|entry| {
        entry.len() == 3
            && ["repository", "branch", "check"]
                .iter()
                .all(|key| entry.get(*key).and_then(non_empty).is_some())
    })
}

fn github(settings: &Settings) -> Result<(), String> {
    known_keys("github", settings, &GITHUB_KEYS)?;
    if variable(settings, "secret_env")?.is_none() {
        return Err(
            "github: secret_env names the environment variable that holds the webhook secret"
                .into(),
        );
    }
    let organisation = text("github", settings, "organisation")?;
    if !list(settings, "repositories", repository) {
        return Err("github: repositories must be a list of owner/name strings".into());
    }
    let listed = settings
        .get("repositories")
        .and_then(Value::as_array)
        .is_some_and(|listed| !listed.is_empty());
    if organisation.is_none() && !listed {
        return Err("github: name an organisation or repositories to accept".into());
    }
    if !list(settings, "external_consumers", consumer) {
        return Err(
            "github: external_consumers must be a list of consumer names (lowercase letters, digits, -)"
                .into(),
        );
    }
    whole(settings, "max_body_bytes", None)?;
    text("github", settings, "host")?;
    whole(settings, "port", Some(65535))?;
    variable(settings, "reconcile_token_env")?;
    if !list(settings, "head_checks", head_check) {
        return Err(
            "github: head_checks must be a list of {repository, branch, check} strings".into(),
        );
    }
    Ok(())
}

fn claude_code(settings: &Settings) -> Result<(), String> {
    known_keys("claude_code", settings, &CLAUDE_CODE_KEYS)?;
    // `host` has a default, so a null there is a value and no text; the others are unset by null
    if settings
        .get("host")
        .is_some_and(|host| non_empty(host).is_none())
    {
        return Err("claude_code: host must be a non-empty string".into());
    }
    for key in ["key", "branch", "key_format", "redactor"] {
        text("claude_code", settings, key)?;
    }
    Ok(())
}
