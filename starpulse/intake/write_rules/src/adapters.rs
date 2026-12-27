//! The rules of each adapter kind's settings. Each refusal names the key to fix.

use serde_json::{Map, Value};

const GITHUB_KEYS: [&str; 13] = [
    "clones",
    "external_consumers",
    "head_checks",
    "host",
    "machines",
    "max_body_bytes",
    "organisation",
    "port",
    "reconcile_token_env",
    "repositories",
    "secret_env",
    "summary_checks",
    "token_env",
];
/// The settings of an adapter a sender posts to: its password's variable, the machines whose events it keeps and
/// the run adapter whose status labels its Step events carry.
const SENDER_KEYS: [&str; 3] = ["adapter", "machines", "token_env"];
const CLAUDE_CODE_KEYS: [&str; 6] = ["branch", "host", "key", "key_format", "port", "redactor"];

pub type Settings = Map<String, Value>;
/// What one kind of adapter finds wrong with its settings.
pub type Rules = fn(&Settings) -> Result<(), String>;

/// The rules of the kind `adapter`, None when no adapter is called that.
#[must_use]
pub fn rules(adapter: &str) -> Option<Rules> {
    match adapter {
        "github" => Some(github),
        "claude_code" => Some(claude_code),
        "job" | "deploy" | "grafana" | "agent" => Some(sender),
        _ => None,
    }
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

fn sender(settings: &Settings) -> Result<(), String> {
    known_keys("adapter", settings, &SENDER_KEYS)?;
    text("adapter", settings, "adapter")?;
    sender_keys("adapter", settings)
}

/// The keys any adapter a sender posts to holds.
fn sender_keys(kind: &str, settings: &Settings) -> Result<(), String> {
    variable(kind, settings, "token_env")?;
    if !list(settings, "machines", |name| non_empty(name).is_some()) {
        return Err(format!("{kind}: machines must be a list of machine names"));
    }
    Ok(())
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
fn variable<'a>(kind: &str, settings: &'a Settings, key: &str) -> Result<Option<&'a str>, String> {
    let name = text(kind, settings, key)?;
    let named = |name: &str| {
        name.bytes().enumerate().all(|(at, byte)| {
            byte.is_ascii_alphabetic() || byte == b'_' || (at > 0 && byte.is_ascii_digit())
        })
    };
    if name.is_some_and(|name| !named(name)) {
        return Err(format!(
            "{kind}: {key} must be the name of an environment variable, not its value"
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

/// Whether `entry` is an object of exactly `keys`, each a non-empty string.
fn of_strings(entry: &Value, keys: &[&str]) -> bool {
    entry.as_object().is_some_and(|entry| {
        entry.len() == keys.len()
            && keys
                .iter()
                .all(|key| entry.get(*key).and_then(non_empty).is_some())
    })
}

/// Whether `clones` is left out or maps each `owner/name` to an absolute path.
fn clones(settings: &Settings) -> bool {
    settings.get("clones").is_none_or(|clones| {
        clones.as_object().is_some_and(|clones| {
            clones.iter().all(|(name, path)| {
                repository(&Value::from(name.as_str()))
                    && path.as_str().is_some_and(|path| path.starts_with('/'))
            })
        })
    })
}

fn github(settings: &Settings) -> Result<(), String> {
    known_keys("github", settings, &GITHUB_KEYS)?;
    sender_keys("github", settings)?;
    if variable("github", settings, "secret_env")?.is_none() {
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
    variable("github", settings, "reconcile_token_env")?;
    let head_check = |entry: &Value| of_strings(entry, &["repository", "branch", "check"]);
    if !list(settings, "head_checks", head_check) {
        return Err(
            "github: head_checks must be a list of {repository, branch, check} strings".into(),
        );
    }
    if !clones(settings) {
        return Err("github: clones must map owner/name to an absolute path".into());
    }
    let summary_check = |entry: &Value| of_strings(entry, &["repository", "check"]);
    if !list(settings, "summary_checks", summary_check) {
        return Err("github: summary_checks must be a list of {repository, check} strings".into());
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
