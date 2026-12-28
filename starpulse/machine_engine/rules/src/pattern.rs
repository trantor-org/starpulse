//! A policy's pattern, written for Python's `re`, run on `fancy-regex` so it matches what it matches there.
//!
//! Some things differ and are spelled out here. Python's `$` also matches before a final newline and its `\Z` does not,
//! where `fancy-regex` has it the other way round; its `\s` takes four separators more; and under `(?i)` it reads the
//! dotted and dotless i as an i. And the two disagree on a few characters' classes (marks, numerics), so a text is
//! matched through a stand-in of the class Python gives each one, and what matched is read from the text itself.

use std::borrow::Cow;
use std::cell::{Cell, RefCell};
use std::collections::HashMap;
use std::iter::Peekable;
use std::ops::Deref;
use std::str::Chars;
use std::sync::{Arc, LazyLock, Mutex, PoisonError};

use fancy_regex::{Regex, RegexBuilder};

/// How far a search may backtrack; the default gives up on a long comment that Python answers.
const BACKTRACK_LIMIT: usize = 100_000_000;
static PYTHON_WORD: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"[\p{L}\p{N}]").expect("a valid class"));
static ENGINE_WORD: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"\w").expect("a valid class"));
/// What Python's `(?i)` reads as one letter and this engine's does not.
const I_CASES: &str = "[iI\u{130}\u{131}]";

/// The flags in force where the pattern is being read, of those its spelling turns on.
#[derive(Clone, Copy, Default)]
struct Flags {
    ignores_case: bool,
    multiline: bool,
}

/// Patterns already built, kept as Python's `re` keeps its own: a rule asks for its pattern at every judgment, and
/// building one costs far more than matching it.
static BUILT: LazyLock<Mutex<HashMap<String, Pattern>>> = LazyLock::new(Mutex::default);
/// How many of them are kept, as many as Python's `re` keeps.
const KEPT: usize = 512;

/// Each pattern's answers by text, held with the pattern, which keeps its address its own.
type Checked = HashMap<usize, (Pattern, HashMap<Box<str>, bool>)>;
thread_local!(static CHECKED: RefCell<Option<Checked>> = const { RefCell::new(None) });
thread_local!(static SEARCHES: Cell<u64> = const { Cell::new(0) });

/// How many checks this thread has run on the engine, one a `Reuse` answered not among them.
#[must_use]
pub fn text_searches() -> u64 {
    SEARCHES.get()
}

/// While one lives, this thread answers a pattern's check of a text it already made: a read judges every lane by the
/// same rules over the same task, so most of its checks repeat. Dropping it forgets them all.
pub struct Reuse(());

impl Reuse {
    #[must_use]
    pub fn start() -> Self {
        CHECKED.set(Some(Checked::default()));
        Self(())
    }
}

impl Drop for Reuse {
    fn drop(&mut self) {
        CHECKED.set(None);
    }
}

/// Shared by every holder of one source, so the engine's lazily built search caches are kept with it.
#[derive(Clone)]
pub struct Pattern(Arc<Compiled>);

impl std::fmt::Debug for Pattern {
    fn fmt(&self, to: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        to.write_str("Pattern")
    }
}

impl Deref for Pattern {
    type Target = Compiled;

    fn deref(&self) -> &Compiled {
        &self.0
    }
}

pub struct Compiled {
    regex: Regex,
    /// The same pattern refusing an empty match, for the place where one was just found.
    consuming: Option<Regex>,
    stand_ins: StandIns,
}

impl Pattern {
    pub fn new(source: &str) -> Result<Self, String> {
        let held = || BUILT.lock().unwrap_or_else(PoisonError::into_inner);
        if let Some(found) = held().get(source) {
            return Ok(found.clone());
        }
        let made = Self::build(source)?;
        let mut held = held();
        if held.len() >= KEPT {
            held.clear();
        }
        held.insert(source.to_owned(), made.clone());
        Ok(made)
    }

    fn build(source: &str) -> Result<Self, String> {
        let stand_ins = StandIns {
            literals: source.chars().filter(|letter| !letter.is_ascii()).collect(),
        };
        let written: String = spelled(source)
            .chars()
            .map(|letter| stand_ins.of(letter))
            .collect();
        let built = |consuming| {
            RegexBuilder::new(&written)
                .backtrack_limit(BACKTRACK_LIMIT)
                .find_not_empty(consuming)
                .build()
                .map_err(|error| error.to_string())
        };
        Ok(Self(Arc::new(Compiled {
            regex: built(false)?,
            // the engine refuses to build one for a pattern that only ever matches empty
            consuming: built(true).ok(),
            stand_ins,
        })))
    }

    pub fn is_match(&self, text: &str) -> Result<bool, String> {
        let key = Arc::as_ptr(&self.0) as usize;
        let held = CHECKED.with_borrow(|checked| checked.as_ref()?.get(&key)?.1.get(text).copied());
        if let Some(answer) = held {
            return Ok(answer);
        }
        SEARCHES.set(SEARCHES.get() + 1);
        let answer = self
            .regex
            .is_match(self.shown(text).as_ref())
            .map_err(|error| error.to_string())?;
        CHECKED.with_borrow_mut(|checked| {
            if let Some(checked) = checked {
                let kept = checked
                    .entry(key)
                    .or_insert_with(|| (self.clone(), HashMap::new()));
                kept.1.insert(text.into(), answer);
            }
        });
        Ok(answer)
    }

    /// The text of each match, as `re.finditer` yields them.
    pub fn found<'t>(&self, text: &'t str) -> Result<Vec<&'t str>, String> {
        let shown = self.shown(text);
        // a stand-in is one character for one, so a match is found in `text` by counting characters
        let (mut at, mut own) = (0, 0);
        let mut to = |byte: usize| {
            let passed = shown[at..byte].chars().count();
            own += text[own..]
                .chars()
                .take(passed)
                .map(char::len_utf8)
                .sum::<usize>();
            at = byte;
            own
        };
        let mut matched = Vec::new();
        let (mut from, mut empty) = (0, false);
        // the engine's own iterator skips an empty match where the one before ended, which `re.finditer` yields
        while from <= shown.len() {
            let regex = if empty {
                self.consuming.as_ref()
            } else {
                Some(&self.regex)
            };
            let found = regex.map_or(Ok(None), |regex| regex.find_from_pos(shown.as_ref(), from));
            let found = found.map_err(|error| error.to_string())?;
            // after an empty match `re` tries the same place for one that consumes, and only then moves on
            if empty && found.as_ref().is_none_or(|found| found.start() != from) {
                from += shown[from..].chars().next().map_or(1, char::len_utf8);
                empty = false;
                continue;
            }
            let Some(found) = found else {
                break;
            };
            let start = to(found.start());
            matched.push(&text[start..to(found.end())]);
            (from, empty) = (found.end(), found.start() == found.end());
        }
        Ok(matched)
    }

    /// `text` with each match written as `with` writes it, as `re.sub` does.
    pub fn replaced(&self, text: &str, with: impl Fn(&str) -> String) -> String {
        let mut written = String::new();
        let mut from = 0;
        for (at, found) in self.placed(text) {
            written.push_str(&text[from..at]);
            written.push_str(&with(found));
            from = at + found.len();
        }
        written.push_str(&text[from..]);
        written
    }

    /// The pieces of `text` between the matches, as `re.split` gives them for a pattern with no group.
    #[must_use]
    pub fn split<'t>(&self, text: &'t str) -> Vec<&'t str> {
        let mut pieces = Vec::new();
        let mut from = 0;
        for (at, found) in self.placed(text) {
            pieces.push(&text[from..at]);
            from = at + found.len();
        }
        pieces.push(&text[from..]);
        pieces
    }

    /// Each match of `text` with the byte it starts at.
    fn placed<'t>(&self, text: &'t str) -> impl Iterator<Item = (usize, &'t str)> {
        // each match is a slice of `text`, so where it starts is its distance from the first byte
        let start = text.as_ptr() as usize;
        let found = self.found(text).unwrap_or_default();
        found
            .into_iter()
            .map(move |found| (found.as_ptr() as usize - start, found))
    }

    fn shown<'t>(&self, text: &'t str) -> Cow<'t, str> {
        if text.is_ascii() {
            return Cow::Borrowed(text);
        }
        Cow::Owned(
            text.chars()
                .map(|letter| self.stand_ins.of(letter))
                .collect(),
        )
    }
}

/// The character the engine reads in place of one it classes differently, in a text and in the pattern alike.
struct StandIns {
    /// The characters beyond ASCII the pattern names, each standing in as itself alone.
    literals: Vec<char>,
}

impl StandIns {
    fn of(&self, letter: char) -> char {
        if letter.is_ascii() {
            return letter;
        }
        let mut buffer = [0; 4];
        let one: &str = letter.encode_utf8(&mut buffer);
        let python = PYTHON_WORD.is_match(one).unwrap_or(false);
        match (python, ENGINE_WORD.is_match(one).unwrap_or(false)) {
            // a letter with no other case, the named one's own from the Yi syllables
            (true, false) => self.own(letter, 0xa000, '\u{aa}'),
            // a symbol, the named one's own from the private use area
            (false, true) => self.own(letter, 0xe000, '\u{a4}'),
            _ => letter,
        }
    }

    fn own(&self, letter: char, block: u32, unnamed: char) -> char {
        self.literals
            .iter()
            .position(|literal| *literal == letter)
            .and_then(|at| char::from_u32(block + u32::try_from(at).ok()?))
            .unwrap_or(unnamed)
    }
}

fn is_i(letter: char) -> bool {
    matches!(letter, 'i' | 'I' | '\u{130}' | '\u{131}')
}

/// `source` with what `fancy-regex` reads otherwise than Python written as it reads it.
fn spelled(source: &str) -> String {
    let mut written = String::with_capacity(source.len());
    let mut letters = source.chars().peekable();
    // the flags of the group being read and of each group around it
    let (mut flags, mut outer) = (Flags::default(), Vec::new());
    // where the items of the class being read begin
    let mut class = None;
    while let Some(letter) = letters.next() {
        match letter {
            '\\' => escape(&mut letters, &mut written, class.is_some(), flags),
            '$' if class.is_none() && !flags.multiline => written.push_str("(?=\\n?\\z)"),
            '[' if class.is_none() => {
                written.push('[');
                written.extend(letters.next_if_eq(&'^'));
                class = Some(written.len());
                if letters.next_if_eq(&']').is_some() {
                    written.push_str("\\]");
                }
            }
            // literals in a Python class, set syntax in this engine's
            '[' | '&' | '~' if class.is_some() => {
                written.push('\\');
                written.push(letter);
            }
            ']' if class.is_some() => {
                if let Some(items) = class.take()
                    && flags.ignores_case
                    && takes_an_i(&written[items..])
                {
                    written.insert_str(items, I_CASES);
                }
                written.push(']');
            }
            '(' if class.is_none() => {
                written.push('(');
                if let Some(inner) = group(&mut letters, &mut written, &mut flags) {
                    outer.push(flags);
                    flags = inner;
                }
            }
            ')' if class.is_none() => {
                flags = outer.pop().unwrap_or(flags);
                written.push(')');
            }
            _ if class.is_none() && flags.ignores_case && is_i(letter) => written.push_str(I_CASES),
            _ => written.push(letter),
        }
    }
    written
}

/// Writes the escape that follows a `\`.
fn escape(letters: &mut Peekable<Chars>, written: &mut String, in_class: bool, flags: Flags) {
    match letters.next() {
        Some('Z') if !in_class => written.push_str("\\z"),
        Some('s') => written.push_str("[\\s\\x1c-\\x1f]"),
        Some('S') => written.push_str("[^\\s\\x1c-\\x1f]"),
        Some(kind @ ('x' | 'u' | 'U')) => {
            let width = match kind {
                'x' => 2,
                'u' => 4,
                _ => 8,
            };
            let digits: String = letters.by_ref().take(width).collect();
            let named = u32::from_str_radix(&digits, 16).ok();
            if !in_class && flags.ignores_case && named.and_then(char::from_u32).is_some_and(is_i) {
                written.push_str(I_CASES);
            } else {
                written.extend(['\\', kind]);
                written.push_str(&digits);
            }
        }
        escaped => {
            written.push('\\');
            written.extend(escaped);
        }
    }
}

/// Whether a case-blind class of `items` takes any form of i.
fn takes_an_i(items: &str) -> bool {
    Regex::new(&format!("(?i)[{items}]")).is_ok_and(|class| {
        ["i", "\u{130}", "\u{131}"]
            .iter()
            .any(|one| class.is_match(one).unwrap_or(false))
    })
}

fn copy_past(letters: &mut Peekable<Chars>, written: &mut String, ends: &[char]) {
    for letter in letters.by_ref() {
        written.push(letter);
        if ends.contains(&letter) {
            break;
        }
    }
}

/// Copies what follows a `(` up to the group's body, answering the flags inside it; `None` when no group opens: a
/// comment, a back reference or flags for the rest of the enclosing group.
fn group(letters: &mut Peekable<Chars>, written: &mut String, flags: &mut Flags) -> Option<Flags> {
    let mut inner = *flags;
    if letters.next_if_eq(&'?').is_none() {
        return Some(inner);
    }
    written.push('?');
    match letters.peek() {
        Some('#') => {
            copy_past(letters, written, &[')']);
            None
        }
        // a name may hold any letter, so it is copied whole: `(?P=name)` is the one that opens no group
        Some('P') => {
            written.extend(letters.next());
            if letters.peek() == Some(&'=') {
                copy_past(letters, written, &[')']);
                None
            } else {
                copy_past(letters, written, &['>']);
                Some(inner)
            }
        }
        Some('<' | '(') => {
            copy_past(letters, written, &['>', '=', '!', ')']);
            Some(inner)
        }
        _ => {
            let mut on = true;
            while let Some(flag) = letters.next_if(|letter| "aimsux-".contains(*letter)) {
                written.push(flag);
                match flag {
                    '-' => on = false,
                    'i' => inner.ignores_case = on,
                    'm' => inner.multiline = on,
                    _ => {}
                }
            }
            if letters.peek() == Some(&')') {
                *flags = inner;
                written.extend(letters.next());
                return None;
            }
            Some(inner)
        }
    }
}
