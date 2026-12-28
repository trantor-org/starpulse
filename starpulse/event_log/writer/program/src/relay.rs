//! The one relay: a thread that publishes each committed outbox row to the events stream and tells the server which the
//! stream took, whose delete the server queues as a write. It reads on a connection of its own, so no publish waits
//! behind a write. Its first pass publishes what a crash left, and the message ids absorb a row published but not yet
//! deleted. A stream that does not answer leaves the rows; one it refuses for good is logged and deleted.

use std::collections::HashSet;
use std::io;
use std::path::Path;
use std::sync::mpsc;
use std::thread;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use async_nats::{Client, ConnectOptions, HeaderMap, Request, RequestErrorKind};
use futures_util::future::join_all;
use mio::Waker;
use rusqlite::{Connection, OpenFlags};
use serde::Deserialize;
use serde_json::{Value, json};
use tokio::sync::mpsc::{UnboundedReceiver, UnboundedSender, unbounded_channel};

/// The rows one pass sends together.
const PAGE: u32 = 500;
/// How long a request waits for the server's answer, and a read for the store.
const TIMEOUT: Duration = Duration::from_secs(5);
/// How long a failed pass waits before the next.
const RETRY: Duration = Duration::from_secs(1);

/// Where to publish, and the `JetStream` API requests that declare the stream and its readers' consumers, as
/// `bridge.following.durable.relay_declaration` writes them.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Relay {
    url: String,
    /// The `(subject, body)` of each request, in order.
    declare: Vec<(String, Value)>,
}

/// What the server tells the relay.
pub(crate) enum Note {
    /// A batch ended, which may have queued rows.
    Committed,
    /// The delete of these rows committed.
    Deleted(Vec<String>),
    /// The delete of these rows did not land, so it is asked for again.
    Kept(Vec<String>),
}

/// The rows the stream is done with, and the commit-to-ack seconds of those it stored.
pub(crate) struct Acked {
    pub(crate) ids: Vec<String>,
    pub(crate) took: Vec<f64>,
}

/// The server's end of the relay's thread.
pub(crate) struct Link {
    notes: UnboundedSender<Note>,
    pub(crate) acked: mpsc::Receiver<Acked>,
}

impl Link {
    pub(crate) fn note(&self, note: Note) {
        let _ = self.notes.send(note); // the thread ends with the process
    }
}

/// An outbox row to publish.
struct Row {
    event_id: String,
    stream: String,
    /// The event's fields as the store holds them, which are JSON already.
    fields: String,
    /// The commit's moment in epoch seconds; a row an earlier release wrote has none.
    at: Option<f64>,
}

/// What the stream did with a row.
enum Sent {
    /// The stream has it, with its commit-to-ack seconds unless it already held a copy.
    Stored(Option<f64>),
    Refused,
}

/// Start the thread that relays the outbox of the store at `store`, waking the server with `waker` for each pass that
/// has rows to delete.
pub(crate) fn start(relay: Relay, store: &Path, waker: Waker) -> io::Result<Link> {
    let flags = OpenFlags::SQLITE_OPEN_READ_ONLY | OpenFlags::SQLITE_OPEN_NO_MUTEX;
    let reader = Connection::open_with_flags(store, flags).map_err(io::Error::other)?;
    reader.busy_timeout(TIMEOUT).map_err(io::Error::other)?;
    let runtime = tokio::runtime::Builder::new_current_thread()
        .enable_all()
        .build()?;
    let options = ConnectOptions::new()
        .retry_on_initial_connect()
        .request_timeout(Some(TIMEOUT));
    let client = runtime
        .block_on(options.connect(&relay.url))
        .map_err(io::Error::other)?;
    let (notes, inbox) = unbounded_channel();
    let (answer, acked) = mpsc::channel();
    let pump = Pump {
        client,
        declare: relay.declare,
        reader,
        inbox,
        answer,
        waker,
        sent: HashSet::new(),
    };
    thread::Builder::new()
        .name("event-relay".to_owned())
        .spawn(move || runtime.block_on(pump.run()))?;
    Ok(Link { notes, acked })
}

struct Pump {
    client: Client,
    declare: Vec<(String, Value)>,
    reader: Connection,
    inbox: UnboundedReceiver<Note>,
    answer: mpsc::Sender<Acked>,
    waker: Waker,
    /// The rows the stream is done with whose delete has not committed.
    sent: HashSet<String>,
}

impl Pump {
    /// Publish what waits, then what each note brings, until the server drops its end.
    async fn run(mut self) {
        let mut declared = false;
        loop {
            while let Ok(note) = self.inbox.try_recv() {
                self.settle(note).await;
            }
            match self.pass(&mut declared).await {
                Ok(true) => {}
                Ok(false) => match self.inbox.recv().await {
                    Some(note) => self.settle(note).await,
                    None => return,
                },
                Err(reason) => {
                    eprintln!("starpulse-writer: publishing events failed; retrying: {reason}");
                    declared = false;
                    tokio::time::sleep(RETRY).await;
                }
            }
        }
    }

    async fn settle(&mut self, note: Note) {
        match note {
            Note::Committed => {}
            Note::Deleted(ids) => {
                for id in ids {
                    self.sent.remove(&id);
                }
            }
            Note::Kept(ids) => {
                eprintln!(
                    "starpulse-writer: deleting {} published event(s) failed; retrying",
                    ids.len()
                );
                tokio::time::sleep(RETRY).await;
                let took = Vec::new();
                self.hand(Acked { ids, took });
            }
        }
    }

    /// Give the server rows to delete; a server that is gone takes none.
    fn hand(&self, acked: Acked) {
        if self.answer.send(acked).is_ok()
            && let Err(error) = self.waker.wake()
        {
            eprintln!("starpulse-writer: the relay could not wake the writer: {error}");
        }
    }

    /// Send the first page of rows not yet sent, in order and without waiting between them; false when none waits.
    async fn pass(&mut self, declared: &mut bool) -> Result<bool, String> {
        let rows = self.pending().map_err(|error| error.to_string())?;
        if rows.is_empty() {
            return Ok(false);
        }
        if !*declared {
            self.declare().await?; // the stream drops a message no consumer wants
            *declared = true;
        }
        let sends = join_all(rows.iter().map(|row| publish(&self.client, row))).await;
        let mut acked = Acked {
            ids: Vec::new(),
            took: Vec::new(),
        };
        let mut failed = None;
        for (row, sent) in rows.into_iter().zip(sends) {
            match sent {
                Ok(Sent::Stored(took)) => acked.took.extend(took),
                Ok(Sent::Refused) => eprintln!(
                    "starpulse-writer: event {} is refused by the stream and not published",
                    row.event_id
                ),
                Err(reason) => {
                    failed = Some(reason);
                    continue;
                }
            }
            acked.ids.push(row.event_id);
        }
        if !acked.ids.is_empty() {
            self.sent.extend(acked.ids.iter().cloned());
            self.hand(acked);
        }
        failed.map_or(Ok(true), Err)
    }

    fn pending(&self) -> rusqlite::Result<Vec<Row>> {
        let sent = json!(self.sent).to_string();
        self.reader
            .prepare_cached(
                "SELECT event_id, stream, fields, \
                 unixepoch(substr(at, 1, 19)) + CAST(substr(at, 20) AS REAL) FROM event_outbox \
                 WHERE event_id NOT IN (SELECT value FROM json_each(?1)) ORDER BY seq LIMIT ?2",
            )?
            .query_map((sent, PAGE), |row| {
                Ok(Row {
                    event_id: row.get(0)?,
                    stream: row.get(1)?,
                    fields: row.get(2)?,
                    at: row.get(3)?,
                })
            })?
            .collect()
    }

    /// Create the stream and its consumers; a stream an older release made for other subjects is updated.
    async fn declare(&self) -> Result<(), String> {
        for (subject, body) in &self.declare {
            let mut refused = self.ask(subject, body).await?;
            if refused.is_some() && subject.contains(".STREAM.CREATE.") {
                let update = subject.replace(".STREAM.CREATE.", ".STREAM.UPDATE.");
                refused = self.ask(&update, body).await?;
            }
            if let Some(error) = refused {
                return Err(format!("{subject} was refused: {error}"));
            }
        }
        Ok(())
    }

    /// The error the server's API answered `body` on `subject` with, none when it took it.
    async fn ask(&self, subject: &str, body: &Value) -> Result<Option<Value>, String> {
        let reply = self
            .client
            .request(subject.to_owned(), body.to_string().into())
            .await
            .map_err(|error| format!("{subject}: {error}"))?;
        let mut answer: Value =
            serde_json::from_slice(&reply.payload).map_err(|error| error.to_string())?;
        Ok(answer.get_mut("error").map(Value::take))
    }
}

/// Publish `row` under its event id and wait for the stream's ack.
async fn publish(client: &Client, row: &Row) -> Result<Sent, String> {
    let body = format!(
        r#"{{"stream":{},"event_id":{},"fields":{},"at":{}}}"#,
        json!(row.stream),
        json!(row.event_id),
        row.fields,
        json!(row.at),
    );
    let mut headers = HeaderMap::new();
    headers.insert("Nats-Msg-Id", row.event_id.as_str());
    let request = Request::new().payload(body.into()).headers(headers);
    // `event_log.outbox.stream.subject_of`
    let reply = match client
        .send_request(format!("events.{}", row.stream), request)
        .await
    {
        Ok(reply) => reply,
        Err(error) if error.kind() == RequestErrorKind::MaxPayloadExceeded => {
            return Ok(Sent::Refused);
        }
        Err(error) => return Err(error.to_string()),
    };
    let ack: Value = serde_json::from_slice(&reply.payload).map_err(|error| error.to_string())?;
    if let Some(error) = ack.get("error") {
        return Err(error.to_string());
    }
    // a copy the stream already held is not timed
    if ack["duplicate"] == true {
        return Ok(Sent::Stored(None));
    }
    let now = SystemTime::now().duration_since(UNIX_EPOCH);
    let now = now.map_or(0.0, |since| since.as_secs_f64());
    Ok(Sent::Stored(row.at.map(|at| (now - at).max(0.0))))
}
