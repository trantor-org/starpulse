//! The store as the writer holds it: one connection, which commits the writes that wait in one transaction, each in a
//! savepoint of its own, and answers them once it has ended.

use std::io;
use std::path::Path;
use std::rc::Rc;
use std::time::{Duration, Instant};

use rusqlite::{Connection, ErrorCode, OpenFlags, Transaction, TransactionBehavior};
use serde::Serialize;
use serde_json::Value;

use crate::board;
use crate::create;
use crate::guard::Rules;
use crate::machines::Machines;
use crate::refusal::{Invalid, truthy};
use crate::writes::{Stop, Write};

/// How long a write waits on another process's lock: less than the 30 s a caller waits for its answer, so a caller hears
/// that the store stayed locked.
const BUSY_TIMEOUT: Duration = Duration::from_secs(25);

/// `BUSY_TIMEOUT`, or the milliseconds a test names so it need not wait that long for a locked store's answer.
fn busy_wait() -> Duration {
    std::env::var("STARPULSE_WRITER_BUSY_MS")
        .ok()
        .and_then(|millis| millis.parse().ok())
        .map_or(BUSY_TIMEOUT, Duration::from_millis)
}

/// The most the -wal file keeps after a checkpoint resets it; every connection to the store sets the same.
const WAL_SIZE_LIMIT: u32 = 64 * 1024 * 1024;

/// How long a batch takes writes, from when it holds the lock: one that has not joined by then waits for the next.
const BATCH_WORK: Duration = Duration::from_millis(8);
/// Overrides `BATCH_WORK`, in milliseconds, for a test that needs its writes in one batch however slow the host is.
const BATCH_WORK_ENV: &str = "STARPULSE_WRITER_BATCH_WORK_MS";

/// What a caller is told, as one line of JSON.
#[derive(Debug, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum Reply {
    /// The write is committed.
    Ok(Value),
    /// The request names no write, or its record has the wrong shape: the store was not touched.
    Refused(String),
    /// The write's rules do not allow it: none of it was kept.
    Invalid(Invalid),
    /// The write raised and none of it landed.
    Failed { r#type: &'static str, error: String },
    /// The writer is stopping and had not read the write: send it again.
    Resend(bool),
}

/// What a write cost its caller and its batch, in seconds.
#[derive(Debug, Serialize)]
pub struct Lock {
    /// From the write's arrival to the start of its work: what a client of the release before records as its wait.
    waited: f64,
    /// From the start of the write's work to this answer: the rest of the caller's send is its wait for the writer.
    worked: f64,
    /// How long its batch held the write lock: none for one that never got it.
    #[serde(skip_serializing_if = "Option::is_none")]
    held: Option<f64>,
}

/// A reply with, for a write that asked for the lock, what that cost: the caller records it as the writer's.
#[derive(Debug, Serialize)]
pub struct Answer {
    #[serde(flatten)]
    reply: Reply,
    #[serde(skip_serializing_if = "Option::is_none")]
    lock: Option<Lock>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub(crate) timed: Option<Timed>,
}

/// What the writer timed of its own work, which no caller waits on: the caller whose answer carries it records it,
/// since the writer serves no metrics.
#[derive(Debug, Default, Serialize)]
pub struct Timed {
    /// The commit-to-ack seconds of each event published.
    pub(crate) published: Vec<f64>,
    /// The wait and hold of each delete of published rows.
    pub(crate) writes: Vec<(f64, Option<f64>)>,
}

/// The most of each kept while no caller takes them.
const TIMED_KEPT: usize = 4096;

impl Timed {
    pub(crate) fn publishes(&mut self, took: Vec<f64>) {
        self.published.extend(took);
        let over = self.published.len().saturating_sub(TIMED_KEPT);
        self.published.drain(..over);
    }

    pub(crate) fn write(&mut self, answer: &Answer) {
        if let Some(lock) = &answer.lock {
            self.writes.push((lock.waited, lock.held));
            let over = self.writes.len().saturating_sub(TIMED_KEPT);
            self.writes.drain(..over);
        }
    }

    /// What has been timed since the last one taken, none when nothing has.
    pub(crate) fn take(&mut self) -> Option<Self> {
        (!self.published.is_empty() || !self.writes.is_empty()).then(|| std::mem::take(self))
    }
}

impl Answer {
    /// Whether the write committed.
    pub(crate) fn committed(&self) -> bool {
        matches!(self.reply, Reply::Ok(_))
    }

    /// The answer to a request that names no write: the store was not touched.
    pub(crate) fn refused(reason: String) -> Self {
        Self {
            reply: Reply::Refused(reason),
            lock: None,
            timed: None,
        }
    }
}

/// A write that waits for its batch: who sent it and when it arrived.
pub(crate) struct Queued<C> {
    pub(crate) caller: C,
    pub(crate) write: Write,
    pub(crate) arrived: Instant,
    /// What the rules said of a write judged before its batch, none until it is judged.
    pub(crate) judgement: Option<Judgement>,
    /// How often its row has moved under its judgement.
    pub(crate) moves: u32,
}

impl<C> Queued<C> {
    /// Whether it may join a batch: a write judged before one has been.
    pub(crate) fn ready(&self) -> bool {
        self.judgement.is_some() || !self.write.prejudged()
    }
}

/// How many judgements a write gets before a row that keeps moving refuses it, as many as a Python edit reads.
const ATTEMPTS: u32 = 5;
const STALE: &str = "the task's History changed while it was being written";

/// What was read of a write's rules before its batch.
pub(crate) enum Judgement {
    /// What the rules said of a task write, and the row version they judged, none when it could not be judged.
    Task {
        over: Option<Version>,
        outcome: Result<(), Stop>,
    },
    /// The verdicts of creates, which have no row to recheck; none when they could not be read.
    Creates(Option<create::Judged>),
}

/// The rules last loaded, with the enabled adapters and governing policy hashes they came from.
pub(crate) type Cache = Option<((Vec<String>, Vec<String>), Rc<Rules>)>;

/// The version of a write's row, none for a row the store did not hold.
#[derive(PartialEq)]
pub(crate) struct Version(Option<i64>);

/// A batch that has ended: the writes to answer, and one whose row moved, to be judged again.
pub(crate) struct Batch<C> {
    pub(crate) done: Vec<Done<C>>,
    pub(crate) moved: Option<Queued<C>>,
}

/// A write of a batch that has ended, to be answered.
pub(crate) struct Done<C> {
    pub(crate) caller: C,
    reply: Reply,
    waited: Duration,
    started: Instant,
    held: Option<Duration>,
}

impl<C> Done<C> {
    /// Its caller and what to tell them, timed as of now.
    pub(crate) fn answer(self) -> (C, Answer) {
        let lock = Lock {
            waited: self.waited.as_secs_f64(),
            worked: self.started.elapsed().as_secs_f64(),
            held: self.held.map(|held| held.as_secs_f64()),
        };
        let answer = Answer {
            reply: self.reply,
            lock: Some(lock),
            timed: None,
        };
        (self.caller, answer)
    }
}

pub struct Store {
    connection: Connection,
    /// The connection rules are judged on: it writes nothing and takes no write lock.
    reader: Connection,
    rules: Cache,
    /// The machines events have been placed on.
    machines: Machines,
    batch_work: Duration,
}

impl Store {
    /// Open the store a migrate made at `path`; it is never created here.
    pub fn open(path: &Path) -> rusqlite::Result<Self> {
        let flags = OpenFlags::SQLITE_OPEN_READ_WRITE | OpenFlags::SQLITE_OPEN_NO_MUTEX;
        let connection = Connection::open_with_flags(path, flags)?;
        connection.busy_timeout(busy_wait())?;
        // no commit checkpoints: the Page API's thread does, so no caller waits on one
        connection.execute_batch(&format!(
            "PRAGMA synchronous=NORMAL; PRAGMA journal_size_limit={WAL_SIZE_LIMIT}; PRAGMA foreign_keys=ON; \
             PRAGMA wal_autocheckpoint=0"
        ))?;
        // refresh the planner statistics, which a worker that only reads cannot. Stale ones only slow a read, so it
        // never waits for the lock: a write behind it would be given up on before it is answered as locked.
        connection.busy_timeout(Duration::ZERO)?;
        if let Err(error) = connection.execute_batch("PRAGMA optimize=0x10002") {
            eprintln!("starpulse-writer: the planner statistics were not refreshed: {error}");
        }
        connection.busy_timeout(busy_wait())?;
        let flags = OpenFlags::SQLITE_OPEN_READ_ONLY | OpenFlags::SQLITE_OPEN_NO_MUTEX;
        let reader = Connection::open_with_flags(path, flags)?;
        reader.busy_timeout(busy_wait())?;
        Ok(Self {
            connection,
            reader,
            rules: None,
            batch_work: std::env::var(BATCH_WORK_ENV)
                .ok()
                .and_then(|ms| ms.parse().ok())
                .map_or(BATCH_WORK, Duration::from_millis),
            machines: Machines::default(),
        })
    }

    /// Judge `write` on the read connection, over one snapshot of the store.
    pub(crate) fn judge(&mut self, write: &Write) -> Option<Judgement> {
        if let Write::CreateTasks(creates) = write {
            // a read that fails leaves the batch to judge them, where the failure reaches the caller
            let judged = self
                .reader
                .unchecked_transaction()
                .map_err(Stop::from)
                .and_then(|snapshot| creates.judge(&snapshot, &mut self.rules));
            return Some(Judgement::Creates(judged.ok()));
        }
        let task_write = write.judged()?;
        let judged = (|| {
            let snapshot = self.reader.unchecked_transaction()?;
            let over = Version(board::version(&snapshot, task_write.name())?);
            let rules = loaded(&snapshot, &mut self.rules)?;
            Ok::<_, rusqlite::Error>((
                over,
                rules
                    .map_err(Stop::Malformed)
                    .and_then(|rules| task_write.judge(&snapshot, &rules)),
            ))
        })();
        Some(match judged {
            Ok((over, Ok(judged))) => {
                let verdict = judged.verdict;
                let outcome = if verdict.ok {
                    Ok(())
                } else {
                    let mut invalid = Invalid::new("rule_refused", verdict.message);
                    invalid.skill = verdict.skill.into();
                    invalid.rule = verdict.rule.into();
                    Err(Stop::Invalid(invalid))
                };
                Judgement::Task {
                    over: Some(over),
                    outcome,
                }
            }
            Ok((over, Err(stop))) => Judgement::Task {
                over: Some(over),
                outcome: Err(stop),
            },
            Err(error) => Judgement::Task {
                over: None,
                outcome: Err(Stop::Store(error)),
            },
        })
    }

    /// Make `first`, and each write `next` hands over until `BATCH_WORK` has passed or none waits, in one transaction;
    /// what is returned has ended with it. A transaction that does not commit fails every write in it.
    pub(crate) fn batch<C>(
        &mut self,
        first: Queued<C>,
        mut next: impl FnMut() -> io::Result<Option<Queued<C>>>,
    ) -> io::Result<Batch<C>> {
        let transaction = match self
            .connection
            .transaction_with_behavior(TransactionBehavior::Immediate)
        {
            Ok(transaction) => transaction,
            Err(error) => {
                let started = Instant::now();
                let done = vec![Done {
                    caller: first.caller,
                    reply: failed(&error),
                    waited: started.duration_since(first.arrived),
                    started,
                    held: None,
                }];
                return Ok(Batch { done, moved: None });
            }
        };
        let locked = Instant::now();
        let mut made = Vec::new();
        let mut lost = None;
        let mut moved = None;
        let mut joining = Some(first);
        while let Some(mut queued) = joining.take() {
            let started = Instant::now();
            let waited = started.duration_since(queued.arrived);
            let judgement = queued.judgement.take();
            let result = match stands(&transaction, &queued.write, judgement) {
                Ok(Standing::Moved) if queued.moves + 1 < ATTEMPTS => {
                    queued.moves += 1;
                    moved = Some(queued);
                    break;
                }
                Ok(Standing::Moved) => {
                    Ok(Err(Invalid::new("rule_refused", STALE.to_owned()).into()))
                }
                Ok(Standing::Stopped(stop)) => Ok(Err(stop)),
                Ok(Standing::Stands(creates)) => saved(
                    &transaction,
                    &queued.write,
                    &mut self.machines,
                    &mut self.rules,
                    creates,
                ),
                Err(error) => Err(error),
            };
            let result = result.unwrap_or_else(|error| {
                lost = Some(error);
                Ok(Value::Null)
            });
            made.push((queued.caller, result, waited, started));
            if lost.is_none() && locked.elapsed() < self.batch_work {
                joining = next()?;
            }
        }
        // dropping the transaction, after a lost batch or a failed COMMIT alike, rolls it back
        let lost = lost.or_else(|| transaction.commit().err());
        let held = Some(locked.elapsed());
        let done = made
            .into_iter()
            .map(|(caller, result, waited, started)| Done {
                caller,
                reply: match (result, &lost) {
                    (Err(Stop::Malformed(reason)), _) => Reply::Refused(reason),
                    (_, Some(error)) => failed(error),
                    (Ok(made), None) => Reply::Ok(made),
                    (Err(Stop::Invalid(invalid)), None) => Reply::Invalid(invalid),
                    (Err(Stop::Store(error)), None) => failed(&error),
                },
                waited,
                started,
                held,
            })
            .collect();
        Ok(Batch { done, moved })
    }
}

/// Whether a write may be made in the batch that holds the lock.
enum Standing {
    /// It may, with the verdicts read for its creates.
    Stands(Option<create::Judged>),
    Stopped(Stop),
    /// Its row is not the one it was judged over.
    Moved,
}

fn stands(
    transaction: &Transaction,
    write: &Write,
    judgement: Option<Judgement>,
) -> rusqlite::Result<Standing> {
    let (over, outcome) = match judgement {
        Some(Judgement::Creates(judged)) => return Ok(Standing::Stands(judged)),
        Some(Judgement::Task { over, outcome }) => (over, outcome),
        None => return Ok(Standing::Stands(None)),
    };
    if let (Some(task_write), Some(over)) = (write.judged(), over)
        && Version(board::version(transaction, task_write.name())?) != over
    {
        return Ok(Standing::Moved);
    }
    Ok(outcome.map_or_else(Standing::Stopped, |()| Standing::Stands(None)))
}

/// The rules the governing policies bind, parsed and loaded again only when a governing document or an enabled adapter
/// has changed, since a write holds the lock while it asks. Documents that do not load keep the rules loaded before
/// them.
pub(crate) fn loaded(
    db: &Connection,
    held: &mut Cache,
) -> rusqlite::Result<Result<Rc<Rules>, String>> {
    let mut enabled =
        db.prepare_cached("SELECT name FROM adapter_config WHERE enabled ORDER BY name")?;
    let enabled = enabled
        .query_map([], |row| row.get::<_, String>(0))?
        .collect::<rusqlite::Result<Vec<_>>>()?;
    // a version's hash names its document, so the documents are read only when a hash changes
    let mut hashes =
        db.prepare_cached("SELECT hash FROM policies WHERE hash IS NOT NULL ORDER BY name")?;
    let hashes = hashes
        .query_map([], |row| row.get::<_, String>(0))?
        .collect::<rusqlite::Result<Vec<_>>>()?;
    let read = (enabled, hashes);
    if let Some((from, rules)) = held
        && *from == read
    {
        return Ok(Ok(Rc::clone(rules)));
    }
    let enabled = &read.0;
    // a version written twice joins twice, maybe spelled differently: one row a policy
    let mut governing = db.prepare_cached(
        "SELECT v.document FROM policies p JOIN policy_versions v \
         ON v.policy_id = p.id AND v.hash = p.hash GROUP BY p.name ORDER BY p.name",
    )?;
    let governing = governing
        .query_map([], |row| row.get::<_, String>(0))?
        .collect::<rusqlite::Result<Vec<_>>>()?;
    let bindings: Vec<Value> = governing
        .iter()
        .filter_map(|text| serde_json::from_str::<Value>(text).ok())
        .filter(|document| {
            let required = document["requires"]
                .as_array()
                .map_or(&[][..], Vec::as_slice);
            truthy(&document["on"])
                && required
                    .iter()
                    .all(|name| enabled.iter().any(|held| name == held.as_str()))
        })
        .filter_map(|document| document["bindings"].as_array().cloned())
        .flatten()
        .collect();
    Ok(match Rules::load(&bindings) {
        Ok(rules) => {
            let rules = Rc::new(rules);
            *held = Some((read, Rc::clone(&rules)));
            Ok(rules)
        }
        Err(refused) => match held {
            Some((from, rules)) => {
                // said once for these documents, not at every judgement of them
                *from = read;
                eprintln!(
                    "starpulse-writer: the written rules do not load, so the ones before stay: {refused}"
                );
                Ok(Rc::clone(rules))
            }
            None => Err(refused),
        },
    })
}

/// Make `write` in a savepoint of `transaction`, so one that stops keeps nothing and the writes before it stay. The
/// error is one that leaves the whole batch unfit to commit.
fn saved(
    transaction: &Transaction,
    write: &Write,
    machines: &mut Machines,
    rules: &mut Cache,
    judged: Option<create::Judged>,
) -> rusqlite::Result<Result<Value, Stop>> {
    transaction.execute_batch("SAVEPOINT batched")?;
    match write.apply(transaction, machines, rules, judged) {
        // SQLite ends the whole transaction on some errors, a full disk among them
        Err(Stop::Store(error)) if transaction.is_autocommit() => Err(error),
        made => {
            if made.is_err() {
                transaction.execute_batch("ROLLBACK TO batched")?;
            }
            transaction.execute_batch("RELEASE batched")?;
            Ok(made)
        }
    }
}

fn failed(error: &rusqlite::Error) -> Reply {
    eprintln!("starpulse-writer: a write failed: {error}");
    let constraint = error.sqlite_error_code() == Some(ErrorCode::ConstraintViolation);
    Reply::Failed {
        r#type: if constraint {
            "IntegrityError"
        } else {
            "OperationalError"
        },
        error: error.to_string(),
    }
}
