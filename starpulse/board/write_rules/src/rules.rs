//! The board's blocks, what a write rule reads: the task a write leaves and the one it replaces, and what the board
//! holds about them. Each fact is worked out only when a clause asks it.

use std::borrow::Cow;
use std::collections::{HashMap, HashSet};

use serde_json::{Map, Value, json};
use starpulse_contracts::task_values::criteria_kind;
use starpulse_engine::pull_values::{
    checks_verdict, conflict, link_role, proposal_state, read_link_role,
};
use starpulse_machine::{RESULT_FIELD, Subjects, rules, same, text, texts};

pub(crate) use starpulse_machine::strip;

use crate::holds::Holds;
use crate::pattern::Pattern;
use crate::refusal::truthy;

/// A task as a write leaves it, and as it was before, none for a create.
pub struct Record<'a> {
    pub front: &'a Map<String, Value>,
    /// The Markdown body.
    pub body: &'a str,
    pub earlier: Option<&'a Record<'a>>,
}

/// What a fact reads beyond the record.
pub trait Board {
    /// The key of the state of another task, none when the board has no such task.
    fn state_of(&self, task: &str) -> Option<String>;
    /// The key of the state a name spells.
    fn key_of(&self, name: &str) -> String;
    fn archived(&self, task: &str) -> bool;
    /// The open tasks whose `field` holds `value`.
    fn holders(&self, field: &str, value: &str) -> Vec<String>;
    /// The kind of an open task, none once it has ended.
    fn kind_of(&self, task: &str) -> Option<String>;
    /// The `dependencies` of each task of `ids` the board has.
    fn dependencies_of(&self, ids: &[String]) -> HashMap<String, Vec<String>>;
    fn matrix(&self) -> &Value;
    /// The task's pull request links, as `(role, repository, number)`.
    fn linked(&self, uuid: &str) -> Vec<(String, String, i64)>;
    fn pull_of(&self, repo: &str, number: i64) -> Option<Value>;
    /// The verdict that counts on the pull request of the result `name` of the task of `uuid`, none when none does.
    fn result_of(&self, uuid: &str, repo: &str, number: i64, name: &str) -> Option<String>;
    fn trail_of(&self, machine: &str, task: &str) -> Vec<Value>;
    /// The keys of the owner's list the task field `field` (`kind` or `type`) takes, none where no list is applied.
    fn listed(&self, field: &str) -> Vec<String>;
}

const WAITS: [&str; 2] = [criteria_kind::EVENT, criteria_kind::MILESTONE];
/// The roles a linked pull request is read under: `reference` is a `cites` link to one another open task delivers.
const ROLES: &[&str] = &[
    link_role::DELIVERS,
    link_role::CITES,
    read_link_role::REFERENCE,
];

/// How a block reads `field` in each record of its subject.
type Read = for<'a, 'f, 'r> fn(&'a Facts<'f, 'r>, &str) -> Result<Vec<Cow<'a, Value>>, String>;

fn owned<'a>(values: Vec<Value>) -> Vec<Cow<'a, Value>> {
    values.into_iter().map(Cow::Owned).collect()
}

/// The subjects a write rule may read, each with its block.
pub(crate) const BLOCKS: [(&str, Read); 10] = [
    ("task", |facts, field| {
        Ok(vec![facts.task(facts.record, field)])
    }),
    ("task_before", |facts, field| Ok(facts.task_before(field))),
    ("dependency_link", |facts, field| {
        Ok(owned(facts.dependency_links(field)))
    }),
    ("named_task", |facts, _| facts.named_tasks().map(owned)),
    ("added_dependency", |facts, field| {
        Ok(owned(facts.added_dependencies(field)))
    }),
    ("linked_pull_request", |facts, field| {
        facts.pulls(&facts.linked(ROLES), field).map(owned)
    }),
    ("added_pull_request", |facts, field| {
        facts.pulls(&facts.added_pulls()?, field).map(owned)
    }),
    ("referenced_pull_request", |facts, field| {
        facts.pulls(&facts.referenced_pulls()?, field).map(owned)
    }),
    ("pull_request", |facts, field| {
        facts
            .pulls(&facts.work_pulls(facts.record), field)
            .map(owned)
    }),
    ("trail", |facts, field| {
        let task = facts.record.held("id");
        Ok(owned(vec![Value::Array(
            facts.board.trail_of(field, &task),
        )]))
    }),
];

/// The pull requests whose pages `record` names in `references`, each once.
fn named_pulls(record: &Record) -> Result<Vec<(String, i64)>, String> {
    let page = Pattern::new(r"github\.com/[^/\s]+/[^/\s]+/pull/\d+")?;
    let text = record.values("references").join("\n");
    let mut named: Vec<(String, i64)> = Vec::new();
    for found in page.found(&text)? {
        let parts: Vec<&str> = found.split('/').collect();
        if let [_, owner, name, _, number] = parts[..]
            && let Ok(number) = number.parse()
        {
            let pull = (format!("{owner}/{name}"), number);
            if !named.contains(&pull) {
                named.push(pull);
            }
        }
    }
    Ok(named)
}

impl Record<'_> {
    fn values(&self, name: &str) -> Vec<String> {
        self.front.get(name).map(texts).unwrap_or_default()
    }

    /// `str(front.get(name) or "")`.
    fn held(&self, name: &str) -> String {
        self.front
            .get(name)
            .filter(|value| truthy(value))
            .map(text)
            .unwrap_or_default()
    }

    fn id(&self) -> String {
        strip(&self.held("id")).to_owned()
    }
}

/// The subjects of one write.
pub(crate) struct Facts<'f, 'r> {
    pub record: &'f Record<'r>,
    pub board: &'f dyn Board,
    /// The key of the done state.
    pub done: &'f str,
    /// Which tasks a policy holds from done until their work merges.
    pub holds: &'f Holds,
}

impl Subjects for Facts<'_, '_> {
    fn values(&self, subject: &str, field: &str) -> Result<Vec<Cow<'_, Value>>, String> {
        rules::block(&BLOCKS, subject).map_or_else(|| Ok(Vec::new()), |read| read(self, field))
    }
}

/// The task id a `dependencies` value names: `TASK-5#2` depends on `TASK-5`.
fn node(value: &str) -> String {
    strip(value.split('#').next().unwrap_or_default()).to_lowercase()
}

fn nodes(values: &[String]) -> Vec<String> {
    values.iter().map(|value| node(value)).collect()
}

fn lowered(values: &[String]) -> HashSet<String> {
    values.iter().map(|value| value.to_lowercase()).collect()
}

/// Whether `goal` is a dependency of any of `starts`, reading only the tasks the walk reaches, a level at a time.
fn reaches(board: &dyn Board, starts: Vec<String>, goal: &str) -> bool {
    let mut seen: HashSet<String> = starts.iter().cloned().collect();
    let mut frontier = starts;
    while !frontier.is_empty() && !seen.contains(goal) {
        let found = board.dependencies_of(&frontier);
        frontier = found
            .values()
            .flatten()
            .map(|value| node(value))
            .filter(|task| !seen.contains(task))
            .collect::<HashSet<_>>()
            .into_iter()
            .collect();
        seen.extend(frontier.iter().cloned());
    }
    seen.contains(goal)
}

impl Facts<'_, '_> {
    /// The task's field, or the fact StarPulse computes under that name.
    fn task<'a>(&self, record: &'a Record, field: &str) -> Cow<'a, Value> {
        let computed = match field {
            "status" => {
                let status = record.front.get("status").and_then(Value::as_str);
                status.map_or(Value::Null, |status| json!(self.board.key_of(status)))
            }
            "waits" => {
                let mut held = record.front.get("start_criteria").cloned();
                if let Some(Value::Array(items)) = &mut held {
                    items.retain(|item| match item.as_object() {
                        Some(item) => item.get("kind").is_none_or(|kind| {
                            kind.as_str().is_some_and(|kind| WAITS.contains(&kind))
                        }),
                        None => true,
                    });
                }
                held.unwrap_or_default()
            }
            "last_comment" => record
                .values("comments")
                .pop()
                .map_or(Value::Null, Value::String),
            "same_source_tasks" => {
                let own = record.id().to_lowercase();
                let others: Vec<String> = record
                    .values("source")
                    .iter()
                    .flat_map(|value| self.board.holders("source", value))
                    .filter(|task| task.to_lowercase() != own)
                    .collect();
                json!(others)
            }
            "profile_model" => self
                .cell(record)
                .map_or(Value::Null, |cell| cell["model"].clone()),
            "off_profile" => self.cell(record).map_or(Value::Null, |cell| {
                let differs = |part: &&str| {
                    !same(
                        record.front.get(*part).unwrap_or(&Value::Null),
                        &cell[*part],
                    )
                };
                json!(["model", "effort"].iter().any(differs))
            }),
            _ if field.starts_with(RESULT_FIELD) => {
                self.task_result(record, &field[RESULT_FIELD.len()..])
            }
            _ => {
                let held = record.front.get(field);
                return held.map_or_else(Cow::default, Cow::Borrowed);
            }
        };
        Cow::Owned(computed)
    }

    /// The verdict of the result `name` over the work pull requests of `record`: `FAIL` if any is, else `ERROR` if any
    /// is, else `PASS` where there is one and every one passes, else null. A closed one is left out while another is not
    /// closed.
    fn task_result(&self, record: &Record, name: &str) -> Value {
        let (closed, live): (Vec<_>, Vec<_>) =
            self.work_pulls(record)
                .into_iter()
                .partition(|(repo, number)| {
                    let pull = self.board.pull_of(repo, *number);
                    pull.is_some_and(|pull| pull["state"] == proposal_state::CLOSED)
                });
        let uuid = self.record.held("uuid");
        let held: Vec<Option<String>> = if live.is_empty() { closed } else { live }
            .iter()
            .map(|(repo, number)| self.board.result_of(&uuid, repo, *number, name))
            .collect();
        let any = |verdict: &str| held.iter().any(|found| found.as_deref() == Some(verdict));
        if any("FAIL") {
            json!("FAIL")
        } else if any("ERROR") {
            json!("ERROR")
        } else if !held.is_empty() && held.iter().all(|found| found.as_deref() == Some("PASS")) {
            json!("PASS")
        } else {
            Value::Null
        }
    }

    /// The task before the write, no record on a create.
    fn task_before(&self, field: &str) -> Vec<Cow<'_, Value>> {
        self.record
            .earlier
            // a task that stands has an id, which a clause reads to tell a create
            .map(|before| match self.task(before, field) {
                held if held.is_null() && field == "id" => Cow::Owned(Value::Bool(true)),
                held => held,
            })
            .into_iter()
            .collect()
    }

    /// The matrix's cell for the task's kind and size, none where it has none.
    fn cell(&self, record: &Record) -> Option<Value> {
        let named = |name: &str| {
            record
                .front
                .get(name)
                .filter(|value| truthy(value))
                .map(text)
        };
        let (kind, size) = (named("kind")?, named("size")?);
        let cell = &self.board.matrix()[&kind][&size];
        truthy(cell).then(|| cell.clone())
    }

    /// Whether this write adds a dependency that closes a loop, null when it adds none.
    fn closes_loop(&self) -> Value {
        let own = self.record.id();
        let held = lowered(&self.record.values("dependencies"));
        let kept = self
            .record
            .earlier
            .map(|earlier| lowered(&earlier.values("dependencies")));
        // only an added value can close a loop; an older one is not this write's
        if held.is_empty() || kept.is_some_and(|kept| !kept.is_empty() && held.is_subset(&kept)) {
            return Value::Null;
        }
        let mut seen = HashSet::from([own.to_lowercase()]);
        let mut frontier = vec![own];
        while !frontier.is_empty() {
            frontier = frontier
                .iter()
                .flat_map(|value| self.board.holders("dependencies", value))
                .filter(|task| seen.insert(task.to_lowercase()))
                .collect();
        }
        json!(!held.is_disjoint(&seen))
    }

    fn dependency_links(&self, field: &str) -> Vec<Value> {
        let held = self.record.values("dependencies");
        match field {
            "done" => held
                .iter()
                .map(|task| {
                    json!(
                        self.board.archived(task)
                            || self
                                .board
                                .state_of(task)
                                .is_some_and(|key| key == self.done)
                    )
                })
                .collect(),
            "own" => {
                let own = self.record.id().to_lowercase();
                held.iter()
                    .map(|task| json!(task.to_lowercase() == own))
                    .collect()
            }
            "closes_loop" if !held.is_empty() => vec![self.closes_loop(); held.len()],
            _ => Vec::new(),
        }
    }

    /// Whether each other task the needs-attention reason names is done. An id is the prefix of the task's own id
    /// followed by a number.
    fn named_tasks(&self) -> Result<Vec<Value>, String> {
        let own = self.record.id();
        let mut reason = self.record.values("needs_attention").join("\n");
        // the search backtracks at every letter, so a text lacking the id's caseless tail ("-123") is not searched
        let tail = own.trim_start_matches(char::is_alphabetic);
        if !own.is_empty() && reason.contains(tail) {
            let source = format!(r"(?i)(?<![\w-]){}(?![\w-])", fancy_regex::escape(&own));
            let mut kept = String::new();
            let mut from = 0;
            for found in Pattern::new(&source)?.found(&reason)? {
                // each match is a slice of `reason`, so where it starts is its distance from the first byte
                let at = found.as_ptr() as usize - reason.as_ptr() as usize;
                kept.push_str(&reason[from..at]);
                from = at + found.len();
            }
            kept.push_str(&reason[from..]);
            reason = kept;
        }
        let prefix = own.rsplit_once('-').map_or_else(
            || "[A-Z][A-Z0-9]*".to_owned(),
            |(prefix, _)| fancy_regex::escape(prefix).into_owned(),
        );
        let named = Pattern::new(&format!(r"\b{prefix}-\d+\b"))?;
        let found = named.found(&reason)?;
        Ok(found
            .into_iter()
            .map(|task| {
                let done = self
                    .board
                    .state_of(task)
                    .is_some_and(|key| key == self.done);
                json!(done)
            })
            .collect())
    }

    fn added_dependencies(&self, field: &str) -> Vec<Value> {
        let held = nodes(&self.record.values("dependencies"));
        let kept: HashSet<String> = self
            .record
            .earlier
            .map(|earlier| nodes(&earlier.values("dependencies")).into_iter().collect())
            .unwrap_or_default();
        // an older edge is not this write's to judge
        let added: HashSet<&String> = held.iter().filter(|task| !kept.contains(*task)).collect();
        added
            .into_iter()
            .map(|target| match field {
                "kind" => self
                    .board
                    .kind_of(target)
                    .map_or(Value::Null, Value::String),
                "implied" => {
                    let others = held.iter().filter(|via| *via != target).cloned().collect();
                    json!(reaches(self.board, others, target))
                }
                _ => Value::Null,
            })
            .collect()
    }

    /// The task's links of one of `roles`, as `(repository, number)`.
    fn linked(&self, roles: &[&str]) -> Vec<(String, i64)> {
        // a link names a stored task, so a create has none
        if self.record.earlier.is_none() {
            return Vec::new();
        }
        self.board
            .linked(&self.record.held("uuid"))
            .into_iter()
            .filter(|(role, _, _)| roles.contains(&role.as_str()))
            .map(|(_, repo, number)| (repo, number))
            .collect()
    }

    /// The pull requests that are the work of `record`, the task as the write leaves it or as it was, as `work_pulls` of
    /// the board feed counts them: each it `delivers`, else, on a task held from done until its merge, each it `cites`
    /// that no other open task delivers. An open word criterion is the lane rules' to refuse.
    fn work_pulls(&self, record: &Record) -> Vec<(String, i64)> {
        let own = self.linked(&[link_role::DELIVERS]);
        if !own.is_empty() || !self.holds.awaits_merge(record.front) {
            return own;
        }
        self.linked(&[link_role::CITES])
    }

    /// The pull requests this write adds to `references`.
    fn added_pulls(&self) -> Result<Vec<(String, i64)>, String> {
        let kept = self.record.earlier.map(named_pulls).transpose()?;
        let kept = kept.unwrap_or_default();
        let mut added = named_pulls(self.record)?;
        added.retain(|pull| !kept.contains(pull));
        Ok(added)
    }

    /// The pull requests the task delivers, cites or names in `references`.
    fn referenced_pulls(&self) -> Result<Vec<(String, i64)>, String> {
        let mut pulls = self.linked(ROLES);
        for (repo, number) in named_pulls(self.record)? {
            // a link spells the repository as the forge does, a typed page in any case
            if !pulls
                .iter()
                .any(|(other, held)| *held == number && other.eq_ignore_ascii_case(&repo))
            {
                pulls.push((repo, number));
            }
        }
        Ok(pulls)
    }

    /// `field` of each pull request of `links`, one the store does not hold being neither ready, clear, ended nor delivered.
    fn pulls(&self, links: &[(String, i64)], field: &str) -> Result<Vec<Value>, String> {
        match field {
            "number" => return Ok(links.iter().map(|(_, number)| json!(number)).collect()),
            "comment_lines" => return self.comment_lines(links),
            _ => {}
        }
        if let Some(name) = field.strip_prefix(RESULT_FIELD) {
            let uuid = self.record.held("uuid");
            let verdict = |(repo, number): &(String, i64)| {
                let found = self.board.result_of(&uuid, repo, *number, name);
                found.map_or(Value::Null, Value::String)
            };
            return Ok(links.iter().map(verdict).collect());
        }
        let pulls: Vec<Option<Value>> = links
            .iter()
            .map(|(repo, number)| self.board.pull_of(repo, *number))
            .collect();
        let closed = |pull: &Value| pull["state"] == proposal_state::CLOSED;
        // a closed one is not judged ready or clear while another is not closed
        let another_open = pulls
            .iter()
            .any(|pull| pull.as_ref().is_none_or(|pull| !closed(pull)));
        // a closed one is delivered by a landed merge from its own branch, which replaced it
        let merged_branches: Vec<(&String, &Value)> = links
            .iter()
            .zip(&pulls)
            .filter_map(|((repo, _), pull)| Some((repo, pull.as_ref()?)))
            .filter(|(_, pull)| truthy(&pull["landed"]) && truthy(&pull["branch"]))
            .map(|(repo, pull)| (repo, &pull["branch"]))
            .collect();
        Ok(pulls
            .iter()
            .zip(links)
            .map(|(pull, (repo, _))| {
                let Some(pull) = pull else {
                    let judged = ["ready", "clear", "ended", "delivered"].contains(&field);
                    return if judged { json!(false) } else { Value::Null };
                };
                let merged = pull["state"] == proposal_state::MERGED;
                let open = pull["state"] == proposal_state::OPEN;
                match field {
                    "state" => pull["state"]
                        .as_str()
                        .map_or(Value::Null, |state| json!(state.to_uppercase())),
                    "failing" => json!(open && pull["checks"] == checks_verdict::FAILED),
                    "ready" | "clear" if closed(pull) && another_open => Value::Null,
                    "ready" => json!(
                        merged
                            || (open
                                && !truthy(&pull["draft"])
                                && pull["checks"] == checks_verdict::PASSED)
                    ),
                    "clear" => json!(
                        merged
                            || (!truthy(&pull["threads"])
                                && pull["conflict"] != conflict::CONFLICTED
                                && pull["conflict"] != conflict::UNKNOWN)
                    ),
                    "ended" => json!(merged || closed(pull)),
                    "delivered" => json!(
                        merged
                            || (closed(pull) && merged_branches.contains(&(repo, &pull["branch"])))
                    ),
                    _ => pull[field].clone(),
                }
            })
            .collect())
    }

    /// The lines of the task's comments that name each pull request of `links`.
    fn comment_lines(&self, links: &[(String, i64)]) -> Result<Vec<Value>, String> {
        let text = self.record.values("comments").join("\n");
        // Python's `str.splitlines`; the empty line a `\r\n` leaves here names nothing
        let remarks: Vec<&str> = text
            .split(crate::sections::is_break)
            .filter(|line| !line.is_empty())
            .collect();
        links
            .iter()
            .map(|(repo, number)| {
                let (owner, name) = repo.split_once('/').unwrap_or((repo, ""));
                let mut spelled = vec![
                    format!(
                        r"(?i)github\.com/{}/pull/{number}(?!\d)",
                        fancy_regex::escape(repo)
                    ),
                    format!(
                        r"(?i)(?<![\w/#-])(?:{}/)?{}#{number}(?!\d)",
                        fancy_regex::escape(owner),
                        fancy_regex::escape(name)
                    ),
                ];
                // a bare number names the one pull request that holds it
                if links
                    .iter()
                    .all(|(other, held)| held != number || other == repo)
                {
                    spelled.push(format!(r"(?i)(?<![\w/#-])#{number}(?!\d)"));
                }
                let spelled = spelled
                    .iter()
                    .map(|source| Pattern::new(source))
                    .collect::<Result<Vec<_>, _>>()?;
                let mut named = Vec::new();
                for line in &remarks {
                    for pattern in &spelled {
                        if pattern.is_match(line)? {
                            named.push(*line);
                            break;
                        }
                    }
                }
                Ok(json!(named))
            })
            .collect()
    }
}
