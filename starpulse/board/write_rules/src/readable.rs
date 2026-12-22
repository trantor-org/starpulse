//! The `readable` primitive of `starpulse.board.model.readable`: whether a description follows a template. The verdict
//! is the first broken rule with its line in the description, or "" when it reads well.

use std::collections::HashMap;
use std::sync::LazyLock;

use serde_json::{Map, Value};

use crate::pattern::Pattern;
use crate::refusal::truthy;
use crate::rules::{self, is_space, strip};

/// A bare dotted word is a file name only with one of these; any other (`claude.ai`) is a domain name.
const EXTENSIONS: &str = "py pyi md txt rst yaml yml toml json jsonl ini cfg conf env lock sh bash zsh sql html css \
                          scss js jsx ts tsx mjs c h cpp rs go java rb php xml csv log pem service timer j2 tf nix";
const AXES: [&str; 4] = ["reach", "data", "undo", "detect"];
const BEGIN: &str = "<!-- SECTION:DESCRIPTION:BEGIN -->";
const END: &str = "<!-- SECTION:DESCRIPTION:END -->";

fn built(source: &str) -> Pattern {
    Pattern::new(source).expect("a fixed pattern compiles")
}

// a fence line's run of backticks or tildes; a backtick fence's info string holds no backtick
static FENCE: LazyLock<Pattern> = LazyLock::new(|| built(r"^\s*(```+(?=[^`]*$)|~~~+)"));
static ITEM: LazyLock<Pattern> = LazyLock::new(|| built(r"^\s*(?:[-*+]|\d+[.)])\s+"));
static CODE: LazyLock<Pattern> = LazyLock::new(|| built(r"`[^`]*`"));
static URL: LazyLock<Pattern> = LazyLock::new(|| built(r"https?://\S+"));
static TARGET: LazyLock<Pattern> = LazyLock::new(|| built(r"\]\([^)]*\)"));
static ABBREVIATION: LazyLock<Pattern> = LazyLock::new(|| built(r"\b(e\.g|i\.e|etc|vs)\."));
static SENTENCE_END: LazyLock<Pattern> = LazyLock::new(|| built(r"(?<=[.!?])\s+(?![a-z])"));
static PATH: LazyLock<Pattern> = LazyLock::new(|| {
    built(
        // the last alternative: one component after `~/` or `/`, only where a word could start
        r"(?<![\w/.~-])(?:\.{0,2}/|~/)?[\w.-]+(?:/[\w.-]+)+/?|(?<![\w/.~-])[\w-]+(?:\.[\w-]+)*\.[a-z]{1,5}\b|(?<![^\s(\[`])(?<![^\s(\[]`)~?/\.?[A-Za-z_][\w.-]*",
    )
});
static RADIUS: LazyLock<fancy_regex::Regex> = LazyLock::new(|| {
    fancy_regex::Regex::new(
        r"^reach ([0-3]) · data ([0-3]) · undo ([0-3]) · detect ([0-3])\. [^\s\x1c-\x1f]",
    )
    .expect("a fixed pattern compiles")
});

struct Heading {
    name: String,
    optional: bool,
    max_sentences: Option<u64>,
    no_paths: bool,
}

struct BlastRadius {
    heading: String,
    stops: String,
    rollback: String,
    stop_at: u64,
    rollback_at: u64,
}

pub(crate) struct Template {
    headings: Vec<Heading>,
    commands: Vec<String>,
    max_paths: Option<u64>,
    blast_radius: Option<BlastRadius>,
    board_written: Vec<String>,
}

fn count(
    spec: &Map<String, Value>,
    key: &str,
    place: &str,
    floor: u64,
) -> Result<Option<u64>, String> {
    match spec.get(key) {
        None | Some(Value::Null) => Ok(None),
        Some(value) => match value.as_u64().filter(|value| *value >= floor) {
            Some(value) => Ok(Some(value)),
            None => Err(format!(
                "{place}: {key} must be a whole number of at least {floor}"
            )),
        },
    }
}

fn table<'a>(
    spec: &'a Value,
    keys: &[&str],
    place: &str,
) -> Result<&'a Map<String, Value>, String> {
    let Some(spec) = spec.as_object() else {
        return Err(format!("{place}: expected a table"));
    };
    let mut unknown: Vec<&str> = spec
        .keys()
        .map(String::as_str)
        .filter(|key| !keys.contains(key))
        .collect();
    unknown.sort_unstable();
    if unknown.is_empty() {
        return Ok(spec);
    }
    let mut known = keys.to_vec();
    known.sort_unstable();
    Err(format!(
        "{place}: no key {}; known: {}",
        unknown.join(", "),
        known.join(", ")
    ))
}

fn named(spec: &Map<String, Value>, key: &str, place: &str) -> Result<String, String> {
    spec.get(key)
        .and_then(Value::as_str)
        .map(strip)
        .filter(|value| !value.is_empty())
        .map(str::to_owned)
        .ok_or_else(|| format!("{place}: needs `{key}`, a non-empty name"))
}

/// A list of non-empty strings, or why it is not one.
fn strings(spec: &Map<String, Value>, key: &str, refusal: &str) -> Result<Vec<String>, String> {
    let Some(value) = spec.get(key) else {
        return Ok(Vec::new());
    };
    let found: Option<Vec<String>> = value.as_array().and_then(|items| {
        items
            .iter()
            .map(|item| {
                item.as_str()
                    .filter(|item| !item.is_empty())
                    .map(str::to_owned)
            })
            .collect()
    });
    found.ok_or_else(|| refusal.to_owned())
}

/// The template a `readable` primitive declares, or what it cannot read.
pub(crate) fn parse(spec: &Map<String, Value>, place: &str) -> Result<Template, String> {
    let spec = Value::Object(spec.clone());
    let spec = table(
        &spec,
        &[
            "headings",
            "commands",
            "max_paths_per_sentence",
            "blast_radius",
            "board_written",
        ],
        place,
    )?;
    let Some(declared) = spec
        .get("headings")
        .and_then(Value::as_array)
        .filter(|items| !items.is_empty())
    else {
        return Err(format!(
            "{place}: readable needs `headings`, the ordered list of `## ` headings"
        ));
    };
    let mut headings = Vec::new();
    for (number, item) in declared.iter().enumerate() {
        let here = format!("{place}.headings[{number}]");
        let item = table(
            item,
            &["name", "optional", "max_sentences", "no_paths"],
            &here,
        )?;
        headings.push(Heading {
            name: named(item, "name", &here)?,
            optional: item.get("optional").is_some_and(truthy),
            max_sentences: count(item, "max_sentences", &here, 1)?,
            no_paths: item.get("no_paths").is_some_and(truthy),
        });
    }
    let commands = strings(
        spec,
        "commands",
        &format!(
            "{place}: readable `commands` is a list of the prefixes a command line starts with"
        ),
    )?;
    let blast_radius = match spec.get("blast_radius") {
        Some(radius) => {
            let here = format!("{place}.blast_radius");
            let radius = table(
                radius,
                &["heading", "stops", "rollback", "stop_at", "rollback_at"],
                &here,
            )?;
            let stop_at = count(radius, "stop_at", &here, 0)?;
            let rollback_at = count(radius, "rollback_at", &here, 0)?;
            Some(BlastRadius {
                heading: named(radius, "heading", &here)?,
                stops: named(radius, "stops", &here)?,
                rollback: named(radius, "rollback", &here)?,
                stop_at: stop_at.unwrap_or(3),
                rollback_at: rollback_at.unwrap_or(2),
            })
        }
        None => None,
    };
    let board_written = strings(
        spec,
        "board_written",
        &format!(
            "{place}: readable `board_written` is a list of the `## ` headings the board writes"
        ),
    )?;
    Ok(Template {
        headings,
        commands,
        max_paths: count(spec, "max_paths_per_sentence", place, 1)?,
        blast_radius,
        board_written,
    })
}

/// Python's `str.splitlines(keepends=True)`: each line with the break that ends it.
fn lines(text: &str) -> Vec<&str> {
    let mut lines = Vec::new();
    let mut start = 0;
    let mut letters = text.char_indices().peekable();
    while let Some((at, letter)) = letters.next() {
        if !is_break(letter) {
            continue;
        }
        let mut end = at + letter.len_utf8();
        if letter == '\r' && letters.next_if(|(_, next)| *next == '\n').is_some() {
            end += 1;
        }
        lines.push(&text[start..end]);
        start = end;
    }
    if start < text.len() {
        lines.push(&text[start..]);
    }
    lines
}

/// Whether `letter` ends a line, as `str.splitlines` counts it.
fn is_break(letter: char) -> bool {
    matches!(
        letter,
        '\n' | '\r' | '\x0b' | '\x0c' | '\x1c'..='\x1e' | '\u{85}' | '\u{2028}' | '\u{2029}'
    )
}

fn bare(line: &str) -> &str {
    line.trim_end_matches(is_break)
}

fn matched(pattern: &Pattern, text: &str) -> bool {
    pattern.is_match(text).unwrap_or(false)
}

/// The name a `## ` line declares.
fn heading(line: &str) -> Option<&str> {
    let named = line.strip_prefix("## ")?.trim_start_matches(' ');
    if named.chars().next().is_none_or(is_space) {
        return None;
    }
    Some(named.trim_end_matches(' '))
}

fn description(body: &str) -> &str {
    let Some((_, after)) = body.split_once(BEGIN) else {
        return body;
    };
    let after = after.strip_prefix('\n').unwrap_or(after);
    after.split_once(END).map_or(body, |(inside, _)| inside)
}

/// The fenced block the lines read so far leave open, by the run that opened it.
#[derive(Default)]
struct Fences<'a> {
    opening: Option<&'a str>,
}

impl<'a> Fences<'a> {
    /// Whether `line` opens, closes or sits in a fenced block. Only a bare run of the opening fence's character, at
    /// least as long, closes a block.
    fn marked(&mut self, line: &'a str) -> bool {
        let found = FENCE
            .found(line)
            .ok()
            .and_then(|found| found.first().copied());
        let fenced = self.opening.is_some() || found.is_some();
        if let Some(found) = found {
            let run = strip(found);
            match self.opening {
                None => self.opening = Some(run),
                Some(opening)
                    if run.starts_with(opening) && strip(&line[found.len()..]).is_empty() =>
                {
                    self.opening = None;
                }
                Some(_) => {}
            }
        }
        fenced
    }
}

/// The description in `body` without the `board_written` sections, which the board writes and no template judges.
pub(crate) fn judged(template: &Template, body: &str) -> String {
    let mut kept = String::new();
    let (mut open_block, mut skipping) = (Fences::default(), false);
    for line in lines(description(body)) {
        let text = bare(line);
        let fenced = open_block.marked(text);
        if let Some(name) = heading(text).filter(|_| !fenced) {
            skipping = template.board_written.iter().any(|written| written == name);
        }
        // a skipped line stays blank, so a verdict names the line as written
        kept.push_str(if skipping { "\n" } else { line });
    }
    kept.trim_end_matches(is_space).to_owned()
}

/// A line with its number, `fenced` for one inside (or opening or closing) a fenced block.
#[derive(Clone, Copy)]
struct Row<'a> {
    number: usize,
    line: &'a str,
    fenced: bool,
}

struct Section<'a> {
    name: &'a str,
    line: usize,
    rows: Vec<Row<'a>>,
}

fn sections(text: &str) -> (Vec<Row<'_>>, Vec<Section<'_>>) {
    let mut preamble = Vec::new();
    let mut sections: Vec<Section> = Vec::new();
    let mut open_block = Fences::default();
    for (at, line) in lines(text).into_iter().map(bare).enumerate() {
        let number = at + 1;
        let fenced = open_block.marked(line);
        if let Some(name) = heading(line).filter(|_| !fenced) {
            sections.push(Section {
                name,
                line: number,
                rows: Vec::new(),
            });
            continue;
        }
        let row = Row {
            number,
            line,
            fenced,
        };
        match sections.last_mut() {
            Some(section) => section.rows.push(row),
            None => preamble.push(row),
        }
    }
    (preamble, sections)
}

fn prose<'a>(section: &'a Section) -> impl Iterator<Item = Row<'a>> {
    section.rows.iter().copied().filter(|row| !row.fenced)
}

/// `line` without the list marker it opens with.
fn unmarked(line: &str) -> &str {
    let marker = ITEM
        .found(line)
        .ok()
        .and_then(|found| found.first().copied());
    strip(&line[marker.map_or(0, str::len)..])
}

/// The paragraphs and list items of `rows`, each with the line it starts on.
fn blocks<'a>(rows: impl Iterator<Item = Row<'a>>) -> Vec<(usize, String)> {
    let mut blocks: Vec<(usize, String)> = Vec::new();
    let mut open = false;
    for row in rows {
        if strip(row.line).is_empty() {
            open = false;
        } else if let Some(block) = blocks
            .last_mut()
            .filter(|_| open && !matched(&ITEM, row.line))
        {
            block.1.push(' ');
            block.1.push_str(strip(row.line));
        } else {
            blocks.push((row.number, unmarked(row.line).to_owned()));
            open = true;
        }
    }
    blocks
}

/// `text` without the dots that do not end a sentence or name a path: abbreviations, link targets and URLs.
fn plain(text: &str) -> String {
    let text = TARGET.replaced(text, |_| "]".to_owned());
    let text = URL.replaced(&text, |_| "U".to_owned());
    ABBREVIATION.replaced(&text, |found| found.replace('.', ""))
}

fn sentences<'a>(rows: impl Iterator<Item = Row<'a>>) -> Vec<(usize, String)> {
    let mut sentences = Vec::new();
    for (number, block) in blocks(rows) {
        for piece in SENTENCE_END.split(&plain(&block)) {
            if !strip(piece).is_empty() {
                sentences.push((number, piece.replace('`', "")));
            }
        }
    }
    sentences
}

/// The paths `text` names: a token with a slash that opens a path or ends in an extension, or a file name.
fn paths(text: &str) -> Vec<String> {
    PATH.found(&plain(text))
        .unwrap_or_default()
        .into_iter()
        .map(|found| found.trim_end_matches('.'))
        .filter(|path| {
            path.matches('/').count() > 1 || path.starts_with(['/', '.', '~']) || is_file(path)
        })
        .map(str::to_owned)
        .collect()
}

fn is_file(path: &str) -> bool {
    let Some((_, suffix)) = path.rsplit_once('.') else {
        return false;
    };
    (1..=5).contains(&suffix.len())
        && suffix.bytes().all(|byte| byte.is_ascii_lowercase())
        && (path.contains('/') || EXTENSIONS.split_whitespace().any(|known| known == suffix))
}

fn structure(template: &Template, found: &[Section], last: usize) -> Option<String> {
    let mut position = 0;
    for expected in &template.headings {
        match found.get(position) {
            Some(section) if section.name == expected.name => position += 1,
            _ if expected.optional => {}
            Some(section) => {
                return Some(format!(
                    "expected heading `{}`, found `{}` (line {})",
                    expected.name, section.name, section.line
                ));
            }
            None => {
                return Some(format!(
                    "missing heading `{}` (line {})",
                    expected.name,
                    last + 1
                ));
            }
        }
    }
    found.get(position).map(|section| {
        format!(
            "heading `{}` is out of order or not in the template (line {})",
            section.name, section.line
        )
    })
}

fn command<'a>(template: &'a Template, line: &str) -> Option<&'a String> {
    let text = unmarked(line);
    template.commands.iter().find(|prefix| {
        text.strip_prefix(prefix.as_str())
            .is_some_and(|rest| rest.chars().next().is_none_or(is_space))
    })
}

fn prose_rules(
    template: &Template,
    section: &Section,
    rules: &HashMap<&str, &Heading>,
) -> Option<String> {
    for row in prose(section) {
        if let Some(command) = command(template, row.line) {
            return Some(format!(
                "command `{command}` is not in a fenced block (line {})",
                row.number
            ));
        }
    }
    let sentences = sentences(prose(section));
    let heading = rules.get(section.name);
    if let Some(most) = heading.and_then(|heading| heading.max_sentences) {
        let most_held = usize::try_from(most).unwrap_or(usize::MAX);
        if sentences.len() > most_held {
            return Some(format!(
                "`{}` has {} sentences, at most {most} (line {})",
                section.name,
                sentences.len(),
                sentences[most_held].0
            ));
        }
    }
    for row in prose(section) {
        if heading.is_some_and(|heading| heading.no_paths)
            && let Some(named) = paths(row.line).first()
        {
            return Some(format!(
                "`{}` names the path `{named}` (line {})",
                section.name, row.number
            ));
        }
        if let Some(named) = paths(&CODE.replaced(row.line, |_| "'".to_owned())).first() {
            return Some(format!(
                "the path `{named}` is not in backticks (line {})",
                row.number
            ));
        }
    }
    let most = template.max_paths?;
    sentences.iter().find_map(|(number, sentence)| {
        let count = paths(sentence).len();
        (u64::try_from(count).unwrap_or(u64::MAX) > most).then(|| {
            format!("a sentence names {count} paths, at most {most}: list them (line {number})")
        })
    })
}

fn radius(template: &Template, found: &[Section]) -> Option<String> {
    let radius = template.blast_radius.as_ref()?;
    let by_name: HashMap<&str, &Section> = found
        .iter()
        .map(|section| (section.name, section))
        .collect();
    let section = by_name.get(radius.heading.as_str())?;
    let first = prose(section).find(|row| !strip(row.line).is_empty());
    let scores = first.and_then(|row| RADIUS.captures(strip(row.line)).ok().flatten());
    let (Some(first), Some(scores)) = (first, scores) else {
        return Some(format!(
            "`{}` opens with `reach N · data N · undo N · detect N. <sentence>`, each N 0 to 3 (line {})",
            radius.heading,
            first.map_or(section.line, |row| row.number)
        ));
    };
    let score = |axis: usize| {
        scores
            .get(axis + 1)
            .and_then(|score| score.as_str().parse::<u64>().ok())
            .unwrap_or_default()
    };
    let stops = by_name.get(radius.stops.as_str());
    let stop_text = stops.map_or_else(String::new, |stops| {
        prose(stops)
            .map(|row| row.line.to_lowercase())
            .collect::<Vec<_>>()
            .join(" ")
    });
    for (at, axis) in AXES.iter().enumerate() {
        if score(at) >= radius.stop_at && !matched(&built(&format!(r"\b{axis}\b")), &stop_text) {
            return Some(format!(
                "`{axis}` is {} and no `{}` bullet names it (line {})",
                score(at),
                radius.stops,
                stops.map_or(first.number, |stops| stops.line)
            ));
        }
    }
    (score(2) >= radius.rollback_at && !by_name.contains_key(radius.rollback.as_str())).then(|| {
        format!(
            "`undo` is {}, so a `{}` section is required (line {})",
            score(2),
            radius.rollback,
            first.number
        )
    })
}

/// The paragraphs and list items under the `## ` section `name` of the description in `body`; none when it has none.
#[must_use]
pub fn section_items(body: &str, name: &str) -> Vec<String> {
    let (_, found) = sections(description(body));
    found
        .iter()
        .filter(|section| section.name == name)
        .flat_map(|section| blocks(prose(section)))
        .map(|(_, text)| text)
        .collect()
}

/// The first rule the description in `body` breaks, with its line in the description, or "" when it reads well.
pub(crate) fn broken(template: &Template, body: &str) -> String {
    let text = judged(template, body);
    let (preamble, found) = sections(&text);
    if let Some(stray) = preamble
        .iter()
        .find(|row| row.fenced || !strip(row.line).is_empty())
    {
        return format!("text before the first heading (line {})", stray.number);
    }
    if let Some(why) = structure(template, &found, lines(&text).len()) {
        return why;
    }
    let rules: HashMap<&str, &Heading> = template
        .headings
        .iter()
        .map(|heading| (heading.name.as_str(), heading))
        .collect();
    found
        .iter()
        .find_map(|section| prose_rules(template, section, &rules))
        .or_else(|| radius(template, &found))
        .unwrap_or_default()
}

/// Whether the record satisfies a `readable` primitive: the rules judge a create and an edit, not an older text.
pub(crate) fn primitive(template: Template) -> rules::Primitive {
    Box::new(move |record, _| {
        if record.earlier.is_some_and(|earlier| {
            judged(&template, earlier.body) == judged(&template, record.body)
        }) {
            return Ok(true);
        }
        Ok(broken(&template, record.body).is_empty())
    })
}
