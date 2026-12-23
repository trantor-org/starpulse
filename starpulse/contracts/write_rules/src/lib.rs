//! The write rules of the rows several contexts share.

use std::fmt::Write as _;

pub mod preferences;

/// `text` as Python's `repr` writes a string.
#[must_use]
pub fn quoted(text: &str) -> String {
    let quote = if text.contains('\'') && !text.contains('"') {
        '"'
    } else {
        '\''
    };
    let mut written = String::from(quote);
    for letter in text.chars() {
        match letter {
            '\\' => written.push_str("\\\\"),
            '\n' => written.push_str("\\n"),
            '\r' => written.push_str("\\r"),
            '\t' => written.push_str("\\t"),
            _ if letter == quote => {
                written.push('\\');
                written.push(letter);
            }
            _ if letter.is_control() => {
                write!(written, "\\x{:02x}", u32::from(letter)).expect("a String takes any text");
            }
            _ => written.push(letter),
        }
    }
    written.push(quote);
    written
}
