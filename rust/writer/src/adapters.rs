//! The adapter rows: judged by `starpulse-intake` and written.

use rusqlite::{OptionalExtension, Transaction};
use starpulse_intake::adapters::{Settings, rules};

use crate::refusal::Invalid;
use crate::writes::{Stop, from_text, to_text, upsert};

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
    let Some(judge) = rules(adapter) else {
        return Err(
            Invalid::new("unknown_adapter", format!("no adapter is called {adapter}")).into(),
        );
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
