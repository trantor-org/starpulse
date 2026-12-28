//! The paragraphs and list items under a `## ` section of a task's description.

use std::sync::LazyLock;

use crate::pattern::Pattern;
use crate::rules::strip;

const BEGIN: &str = "<!-- SECTION:DESCRIPTION:BEGIN -->";
const END: &str = "<!-- SECTION:DESCRIPTION:END -->";

fn built(source: &str) -> Pattern {
    Pattern::new(source).expect("a fixed pattern compiles")
}

// a fence line's run of backticks or tildes; a backtick fence's info string holds no backtick
static FENCE: LazyLock<Pattern> = LazyLock::new(|| built(r"^\s*(```+(?=[^`]*$)|~~~+)"));
static ITEM: LazyLock<Pattern> = LazyLock::new(|| built(r"^\s*(?:[-*+]|\d+[.)])\s+"));

/// Whether `letter` ends a line, as `str.splitlines` counts it.
pub(crate) fn is_break(letter: char) -> bool {
    matches!(
        letter,
        '\n' | '\r' | '\x0b' | '\x0c' | '\x1c'..='\x1e' | '\u{85}' | '\u{2028}' | '\u{2029}'
    )
}

/// The first match of `pattern` in `line`.
fn first<'a>(pattern: &Pattern, line: &'a str) -> Option<&'a str> {
    pattern.found(line).ok()?.first().copied()
}

/// The name a `## ` line declares.
fn heading(line: &str) -> Option<&str> {
    let named = line.strip_prefix("## ")?.trim_start_matches(' ');
    let opening = &named[..named.chars().next()?.len_utf8()];
    (!strip(opening).is_empty()).then(|| named.trim_end_matches(' '))
}

fn description(body: &str) -> &str {
    let Some((_, after)) = body.split_once(BEGIN) else {
        return body;
    };
    let after = after.strip_prefix('\n').unwrap_or(after);
    after.split_once(END).map_or(body, |(inside, _)| inside)
}

/// The paragraphs and list items under the `## ` section `name` of the description in `body`; none when it has none.
/// A fenced block's lines are no part of them.
#[must_use]
pub fn section_items(body: &str, name: &str) -> Vec<String> {
    let text = description(body).replace("\r\n", "\n");
    let mut items: Vec<String> = Vec::new();
    // the run that opened the fence still open, whether the lines are in the section, and whether an item is open
    let (mut fence, mut wanted, mut open) = (None::<&str>, false, false);
    for line in text.split(is_break) {
        if let Some(found) = first(&FENCE, line) {
            let run = strip(found);
            match fence {
                None => fence = Some(run),
                // only a bare run of the opening fence's character, at least as long, closes a block
                Some(opening)
                    if run.starts_with(opening) && strip(&line[found.len()..]).is_empty() =>
                {
                    fence = None;
                }
                Some(_) => {}
            }
        } else if fence.is_none() {
            if let Some(named) = heading(line) {
                (wanted, open) = (named == name, false);
            } else if wanted {
                let marker = first(&ITEM, line);
                let held = strip(&line[marker.map_or(0, str::len)..]);
                match items.last_mut() {
                    _ if strip(line).is_empty() => open = false,
                    Some(item) if open && marker.is_none() => {
                        item.push(' ');
                        item.push_str(held);
                    }
                    _ => {
                        items.push(held.to_owned());
                        open = true;
                    }
                }
            }
        }
    }
    items
}
