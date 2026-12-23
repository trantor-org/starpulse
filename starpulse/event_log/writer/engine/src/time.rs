//! A time of the epoch, spelled as the store's columns and steps hold it.

use rusqlite::{Transaction, params};

use crate::Stop;

/// 1000-01-01 and 10000-01-01: a time past either is stored as the nearest one a column holds.
const EARLIEST: f64 = -30_610_224_000.0;
const PAST_LATEST: f64 = 253_402_300_800.0;

/// The whole seconds and microseconds of `at`, rounded as Python's `datetime.fromtimestamp` rounds them.
#[expect(
    clippy::cast_possible_truncation,
    clippy::cast_sign_loss,
    reason = "a time in range fits, and its microseconds are 0 to 999999"
)]
#[must_use]
pub fn split(at: f64) -> (i64, u32) {
    let mut seconds = at.trunc();
    let mut micros = ((at - seconds) * 1e6).round_ties_even();
    if micros >= 1e6 {
        seconds += 1.0;
        micros -= 1e6;
    } else if micros < 0.0 {
        seconds -= 1.0;
        micros += 1e6;
    }
    (seconds as i64, micros as u32)
}

fn formatted(
    transaction: &Transaction,
    format: &str,
    seconds: i64,
) -> rusqlite::Result<Option<String>> {
    transaction
        .prepare_cached("SELECT strftime(?1, ?2, 'unixepoch')")?
        .query_row(params![format, seconds], |row| row.get(0))
}

/// `at` in UTC to the second, `YYYY-MM-DDTHH:MM:SSZ`, else None outside the years 1 to 9999. It needs no store.
#[must_use]
pub fn iso_utc(at: f64) -> Option<String> {
    let (at, _) = split(at);
    // 0001-01-01 and 9999-12-31 23:59:59
    if !(-62_135_596_800..=253_402_300_799).contains(&at) {
        return None;
    }
    let (days, second) = (at.div_euclid(86_400), at.rem_euclid(86_400));
    // the civil date of a day of the epoch, counted in 400-year eras from 1 March of year 0
    let days = days + 719_468;
    let (era, day_of_era) = (days.div_euclid(146_097), days.rem_euclid(146_097));
    let year_of_era =
        (day_of_era - day_of_era / 1460 + day_of_era / 36_524 - day_of_era / 146_096) / 365;
    let day_of_year = day_of_era - (365 * year_of_era + year_of_era / 4 - year_of_era / 100);
    let shifted = (5 * day_of_year + 2) / 153;
    let day = day_of_year - (153 * shifted + 2) / 5 + 1;
    let month = if shifted < 10 {
        shifted + 3
    } else {
        shifted - 9
    };
    let year = year_of_era + era * 400 + i64::from(month <= 2);
    Some(format!(
        "{year:04}-{month:02}-{day:02}T{:02}:{:02}:{:02}Z",
        second / 3600,
        second / 60 % 60,
        second % 60
    ))
}

/// `at` as a time column holds it.
pub fn stored(transaction: &Transaction, at: f64) -> Result<String, Stop> {
    stored_with(at, |seconds| {
        Ok(formatted(transaction, "%Y-%m-%d %H:%M:%S", seconds)?)
    })
}

/// `stored`, for a caller that formats the whole seconds on a connection of its own.
pub fn stored_with<E: From<Stop>>(
    at: f64,
    whole: impl FnOnce(i64) -> Result<Option<String>, E>,
) -> Result<String, E> {
    if at >= PAST_LATEST {
        return Ok("9999-12-31 23:59:59.999999".to_owned());
    }
    let (seconds, micros) = split(at.max(EARLIEST));
    let whole =
        whole(seconds)?.ok_or_else(|| Stop::Malformed("a time is out of range".to_owned()))?;
    Ok(format!("{whole}.{micros:06}"))
}
