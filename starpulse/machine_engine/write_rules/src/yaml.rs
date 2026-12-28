//! One YAML document as `PyYAML`'s safe loader on libyaml reads it: libyaml's own parser, then the types YAML 1.1 gives a
//! scalar by its spelling, so `yes`, `0x1F`, `1:30` and `<<` mean here what they mean to `starpulse.yaml_load`.

use std::collections::{HashMap, HashSet};
use std::sync::LazyLock;

use fancy_regex::Regex;
use libyaml_safer::{Event, EventData, Parser, ScalarStyle};
use serde_json::{Map, Number, Value};

const TAG: &str = "tag:yaml.org,2002:";

/// A value and the 1-based line its spelling starts on.
#[derive(Clone, Debug)]
pub(crate) struct Node {
    pub line: u64,
    pub kind: Kind,
    /// A scalar as the file spells it.
    pub spelled: Option<String>,
    /// Where the node starts in the text: an alias keeps its anchor's, as `PyYAML` hands back the same node.
    pub mark: u64,
}

#[derive(Clone, Debug)]
pub(crate) enum Kind {
    Null,
    Bool(bool),
    Int(i64),
    Float(f64),
    Str(String),
    /// A date or time, which no key of a machine takes.
    Date,
    /// A plain `<<`, which as a key merges its value into the mapping.
    Merge,
    /// A plain `=`, a key spelled so and no value.
    Value,
    Seq(Vec<Node>),
    Map(Vec<(Node, Node)>),
}

/// Why a document does not read, at the 1-based line when the reader names one.
#[derive(Debug)]
pub(crate) struct Fault {
    pub line: Option<u64>,
    pub message: String,
}

fn fault(line: u64, message: impl Into<String>) -> Fault {
    Fault {
        line: Some(line),
        message: message.into(),
    }
}

impl Node {
    pub(crate) fn as_str(&self) -> Option<&str> {
        match &self.kind {
            Kind::Str(text) => Some(text),
            _ => None,
        }
    }

    pub(crate) fn entries(&self) -> &[(Node, Node)] {
        match &self.kind {
            Kind::Map(entries) => entries,
            _ => &[],
        }
    }

    pub(crate) fn items(&self) -> &[Node] {
        match &self.kind {
            Kind::Seq(items) => items,
            _ => &[],
        }
    }

    /// The value of the key spelled `name`.
    pub(crate) fn get(&self, name: &str) -> Option<&Node> {
        self.entries()
            .iter()
            .find(|(key, _)| key.as_str() == Some(name))
            .map(|(_, value)| value)
    }

    /// The node of a value already read from JSON, which the YAML reader would not all take back as given; it has no
    /// line in a text.
    pub(crate) fn from_json(value: &Value) -> Self {
        let kind = match value {
            Value::Null => Kind::Null,
            Value::Bool(flag) => Kind::Bool(*flag),
            Value::Number(number) => number.as_i64().map_or_else(
                || Kind::Float(number.as_f64().unwrap_or(f64::NAN)),
                Kind::Int,
            ),
            Value::String(text) => Kind::Str(text.clone()),
            Value::Array(items) => Kind::Seq(items.iter().map(Self::from_json).collect()),
            Value::Object(entries) => Kind::Map(
                entries
                    .iter()
                    .map(|(key, value)| {
                        let key = Self::from_json(&Value::String(key.clone()));
                        (key, Self::from_json(value))
                    })
                    .collect(),
            ),
        };
        let spelled = match &kind {
            Kind::Str(text) => Some(text.clone()),
            _ => None,
        };
        Self {
            line: 1,
            kind,
            spelled,
            mark: 0,
        }
    }

    /// Whether `to_json` keeps all of the value.
    pub(crate) fn is_json(&self) -> bool {
        match &self.kind {
            Kind::Date | Kind::Merge | Kind::Value => false,
            Kind::Float(number) => number.is_finite(),
            Kind::Null | Kind::Bool(_) | Kind::Int(_) | Kind::Str(_) => true,
            Kind::Seq(items) => items.iter().all(Node::is_json),
            Kind::Map(entries) => entries
                .iter()
                .all(|(key, value)| key.as_str().is_some() && value.is_json()),
        }
    }

    /// The value as JSON; a date, or a key that is no string, has no JSON form and reads as null or is left out.
    pub(crate) fn to_json(&self) -> Value {
        match &self.kind {
            Kind::Null | Kind::Date | Kind::Merge | Kind::Value => Value::Null,
            Kind::Bool(flag) => Value::Bool(*flag),
            Kind::Int(number) => Value::from(*number),
            // JSON spells no infinity, so it reads as a value no fact equals
            Kind::Float(number) => Number::from_f64(*number).map_or_else(
                || serde_json::json!({ "nonfinite": number.to_string() }),
                Value::Number,
            ),
            Kind::Str(text) => Value::String(text.clone()),
            Kind::Seq(items) => Value::Array(items.iter().map(Node::to_json).collect()),
            Kind::Map(entries) => Value::Object(
                entries
                    .iter()
                    .filter_map(|(key, value)| Some((key.as_str()?.to_owned(), value.to_json())))
                    .collect::<Map<_, _>>(),
            ),
        }
    }
}

macro_rules! patterns {
    ($($name:ident = $source:expr;)*) => {
        $(static $name: LazyLock<Regex> = LazyLock::new(|| Regex::new($source).expect("a valid pattern"));)*
    };
}

// PyYAML's implicit resolvers, in the order it tries them.
patterns! {
    BOOL = r"^(?:yes|Yes|YES|no|No|NO|true|True|TRUE|false|False|FALSE|on|On|ON|off|Off|OFF)$";
    FLOAT = r"^(?:[-+]?(?:[0-9][0-9_]*)\.[0-9_]*(?:[eE][-+][0-9]+)?|\.[0-9][0-9_]*(?:[eE][-+][0-9]+)?|[-+]?[0-9][0-9_]*(?::[0-5]?[0-9])+\.[0-9_]*|[-+]?\.(?:inf|Inf|INF)|\.(?:nan|NaN|NAN))$";
    INT = r"^(?:[-+]?0b[0-1_]+|[-+]?0[0-7_]+|[-+]?(?:0|[1-9][0-9_]*)|[-+]?0x[0-9a-fA-F_]+|[-+]?[1-9][0-9_]*(?::[0-5]?[0-9])+)$";
    NULL = r"^(?:~|null|Null|NULL|)$";
    DATE = r"^(?:[0-9]{4}-[0-9]{2}-[0-9]{2}|[0-9]{4}-[0-9][0-9]?-[0-9][0-9]?(?:[Tt]|[ \t]+)[0-9][0-9]?:[0-9]{2}:[0-9]{2}(?:\.[0-9]*)?(?:[ \t]*(?:Z|[-+][0-9][0-9]?(?::[0-9]{2})?))?)$";
}

fn matches(pattern: &Regex, text: &str) -> bool {
    pattern.is_match(text).unwrap_or(false)
}

/// The number a spelling the int pattern takes stands for, `None` when it does not fit.
fn int(text: &str) -> Option<i64> {
    let plain = text.replace('_', "");
    let (sign, digits) = match plain.as_bytes().first() {
        Some(b'-') => (-1, &plain[1..]),
        Some(b'+') => (1, &plain[1..]),
        _ => (1, plain.as_str()),
    };
    let value = if digits == "0" {
        0
    } else if let Some(bits) = digits.strip_prefix("0b") {
        i64::from_str_radix(bits, 2).ok()?
    } else if let Some(hex) = digits.strip_prefix("0x") {
        i64::from_str_radix(hex, 16).ok()?
    } else if digits.starts_with('0') {
        i64::from_str_radix(digits, 8).ok()?
    } else {
        digits.split(':').try_fold(0_i64, |total, part| {
            total.checked_mul(60)?.checked_add(part.parse().ok()?)
        })?
    };
    Some(sign * value)
}

fn float(text: &str) -> Option<f64> {
    let plain = text.replace('_', "").to_lowercase();
    let (sign, digits) = match plain.as_bytes().first() {
        Some(b'-') => (-1.0, &plain[1..]),
        Some(b'+') => (1.0, &plain[1..]),
        _ => (1.0, plain.as_str()),
    };
    let value = match digits {
        ".inf" => f64::INFINITY,
        ".nan" => f64::NAN,
        _ => digits.split(':').try_fold(0.0, |total, part| {
            Some(total * 60.0 + part.parse::<f64>().ok()?)
        })?,
    };
    Some(sign * value)
}

/// The type a plain, untagged scalar's spelling gives it.
fn implicit(text: String, line: u64) -> Result<Kind, Fault> {
    let unread = || fault(line, format!("cannot read the number {text}"));
    Ok(if matches(&BOOL, &text) {
        Kind::Bool(matches!(
            text.to_lowercase().as_str(),
            "yes" | "true" | "on"
        ))
    } else if matches(&FLOAT, &text) {
        Kind::Float(float(&text).ok_or_else(unread)?)
    } else if matches(&INT, &text) {
        Kind::Int(int(&text).ok_or_else(unread)?)
    } else if text == "<<" {
        Kind::Merge
    } else if text == "=" {
        Kind::Value
    } else if matches(&NULL, &text) {
        Kind::Null
    } else if matches(&DATE, &text) {
        Kind::Date
    } else {
        Kind::Str(text)
    })
}

/// A scalar under the tag it spells out.
fn tagged(tag: &str, text: String, line: u64) -> Result<Kind, Fault> {
    if tag == "!" {
        return Ok(Kind::Str(text));
    }
    let kind = match tag.strip_prefix(TAG) {
        Some("str") => Some(Kind::Str(text.clone())),
        Some("null") => Some(Kind::Null),
        Some("bool") => match text.to_lowercase().as_str() {
            "yes" | "true" | "on" => Some(Kind::Bool(true)),
            "no" | "false" | "off" => Some(Kind::Bool(false)),
            _ => None,
        },
        Some("int") => int(&text).map(Kind::Int),
        Some("float") => float(&text).map(Kind::Float),
        _ => None,
    };
    kind.ok_or_else(|| {
        fault(
            line,
            format!("could not construct {text:?} as the tag {tag}"),
        )
    })
}

/// A collection takes no tag but its own.
fn own_tag(tag: Option<&str>, own: &str, line: u64) -> Result<(), Fault> {
    match tag {
        None | Some("!") => Ok(()),
        Some(tag) if tag.strip_prefix(TAG) == Some(own) => Ok(()),
        Some(tag) => Err(fault(
            line,
            format!("could not construct a value of the tag {tag}"),
        )),
    }
}

struct Composer<'a, 'b> {
    parser: Parser<&'a mut &'b [u8]>,
    anchors: HashMap<String, Node>,
    /// Every anchor met, those of a collection still being read too.
    named: HashSet<String>,
}

impl Composer<'_, '_> {
    fn next(&mut self) -> Result<Event, Fault> {
        self.parser.parse().map_err(|error| Fault {
            line: error.problem_mark().map(|mark| mark.line + 1),
            message: error.to_string(),
        })
    }

    fn anchor(&mut self, anchor: Option<&String>, line: u64) -> Result<(), Fault> {
        match anchor {
            Some(anchor) if !self.named.insert(anchor.clone()) => {
                Err(fault(line, format!("found duplicate anchor {anchor:?}")))
            }
            _ => Ok(()),
        }
    }

    fn node(&mut self, event: Event) -> Result<Node, Fault> {
        let line = event.start_mark.line + 1;
        let mark = event.start_mark.index;
        let mut spelled = None;
        let (anchor, kind) = match event.data {
            EventData::Alias { anchor } => {
                return self
                    .anchors
                    .get(&anchor)
                    .cloned()
                    .ok_or_else(|| fault(line, format!("found undefined alias {anchor:?}")));
            }
            EventData::Scalar {
                anchor,
                tag,
                value,
                style,
                ..
            } => {
                self.anchor(anchor.as_ref(), line)?;
                spelled = Some(value.clone());
                let kind = match tag {
                    Some(tag) => tagged(&tag, value, line)?,
                    None if style == ScalarStyle::Plain => implicit(value, line)?,
                    None => Kind::Str(value),
                };
                (anchor, kind)
            }
            EventData::SequenceStart { anchor, tag, .. } => {
                self.anchor(anchor.as_ref(), line)?;
                own_tag(tag.as_deref(), "seq", line)?;
                let mut items = Vec::new();
                loop {
                    let event = self.next()?;
                    if matches!(event.data, EventData::SequenceEnd) {
                        break;
                    }
                    items.push(self.node(event)?);
                }
                (anchor, Kind::Seq(items))
            }
            EventData::MappingStart { anchor, tag, .. } => {
                self.anchor(anchor.as_ref(), line)?;
                own_tag(tag.as_deref(), "map", line)?;
                let mut entries = Vec::new();
                loop {
                    let event = self.next()?;
                    if matches!(event.data, EventData::MappingEnd) {
                        break;
                    }
                    let key = self.node(event)?;
                    let event = self.next()?;
                    entries.push((key, self.node(event)?));
                }
                (anchor, Kind::Map(entries))
            }
            _ => return Err(fault(line, "expected a value")),
        };
        let node = Node {
            line,
            kind,
            spelled,
            mark,
        };
        if let Some(anchor) = anchor {
            self.anchors.insert(anchor, node.clone());
        }
        Ok(node)
    }
}

/// The document of `text` as written: aliases followed, merge keys and repeated keys as they stand. `None` when empty.
pub(crate) fn compose(text: &str) -> Result<Option<Node>, Fault> {
    let mut input = text.as_bytes();
    let mut parser = Parser::new();
    parser.set_input_string(&mut input);
    let mut composer = Composer {
        parser,
        anchors: HashMap::new(),
        named: HashSet::new(),
    };
    composer.next()?; // the stream's start
    if matches!(composer.next()?.data, EventData::StreamEnd) {
        return Ok(None);
    }
    let event = composer.next()?;
    let document = composer.node(event)?;
    composer.next()?; // the document's end
    let after = composer.next()?;
    if !matches!(after.data, EventData::StreamEnd) {
        return Err(fault(
            after.start_mark.line + 1,
            "expected a single document in the stream",
        ));
    }
    Ok(Some(document))
}

/// What makes two keys the same one in the mapping Python builds.
fn identity(key: &Node) -> String {
    serde_json::json!([key.as_str().is_some(), key.to_json()]).to_string()
}

/// The pairs of a mapping with those it merges put first, as `PyYAML` flattens one: of a repeated merge key the last
/// counts, the earlier mapping of a list wins, and a key node merged a second time is dropped.
fn flattened(node: &Node) -> Result<Vec<(Node, Node)>, Fault> {
    let mut counted: Vec<(&Node, &Node)> = Vec::new();
    let mut own = Vec::new();
    for (key, value) in node.entries() {
        if !matches!(key.kind, Kind::Merge) {
            own.push((key.clone(), value.clone()));
        } else if let Some(last) = counted.iter_mut().find(|m| m.0.spelled == key.spelled) {
            *last = (key, value);
        } else {
            counted.push((key, value));
        }
    }
    let mut merged = Vec::new();
    let mut seen = HashSet::new();
    for (_, value) in counted {
        let sources: Vec<&Node> = match &value.kind {
            // PyYAML appends the list backwards, so the earlier mapping is written last and wins
            Kind::Seq(items) => items.iter().rev().collect(),
            _ => vec![value],
        };
        for source in sources {
            if !matches!(source.kind, Kind::Map(_)) {
                return Err(fault(
                    value.line,
                    "expected a mapping or list of mappings for merging",
                ));
            }
            let pairs = flattened(source)?.into_iter();
            merged.extend(pairs.filter(|(key, _)| seen.insert(key.mark)));
        }
    }
    merged.extend(own);
    Ok(merged)
}

/// The value Python would build from the composed `node`: merges made, and a repeated key keeping its first place and its
/// last value.
pub(crate) fn construct(node: &Node) -> Result<Node, Fault> {
    let kind = match &node.kind {
        Kind::Seq(items) => Kind::Seq(items.iter().map(construct).collect::<Result<_, _>>()?),
        Kind::Map(_) => {
            let mut entries: Vec<(Node, Node)> = Vec::new();
            let mut places = HashMap::new();
            for (key, value) in flattened(node)? {
                if matches!(key.kind, Kind::Seq(_) | Kind::Map(_)) {
                    return Err(fault(key.line, "found unhashable key"));
                }
                let mut spelled_key = key.clone();
                if matches!(key.kind, Kind::Value) {
                    spelled_key.kind = Kind::Str("=".to_owned());
                }
                let pair = (construct(&spelled_key)?, construct(&value)?);
                if let Some(&place) = places.get(&identity(&spelled_key)) {
                    entries[place] = pair;
                } else {
                    places.insert(identity(&spelled_key), entries.len());
                    entries.push(pair);
                }
            }
            Kind::Map(entries)
        }
        Kind::Merge => return Err(fault(node.line, "could not construct a value from <<")),
        Kind::Value => return Err(fault(node.line, "could not construct a value from =")),
        kind => kind.clone(),
    };
    Ok(Node {
        line: node.line,
        kind,
        spelled: node.spelled.clone(),
        mark: node.mark,
    })
}
