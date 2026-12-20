//! The socket loop: one thread reads the requests, queues their writes and hands the store a batch at a time, so writes
//! never overlap. No timer holds a batch open: it takes the writes that wait.

use std::collections::{HashMap, VecDeque};
use std::io::{self, Read, Write as _};
use std::os::fd::{FromRawFd, IntoRawFd, RawFd};
use std::os::unix::net::{UnixListener as StdListener, UnixStream as StdStream};
use std::time::{Duration, Instant};

use mio::event::Event;
use mio::net::{UnixListener, UnixStream};
use mio::unix::SourceFd;
use mio::{Events, Interest, Poll, Token};
use serde::Serialize;

use crate::store::{Answer, Queued, Reply, Store};
use crate::writes::Write;

const STOP: Token = Token(0);
const LISTENING: Token = Token(1);
/// The largest request read, well past the imported themes a page keeps.
const LONGEST_REQUEST: usize = 16 * 1024 * 1024;
/// How long a reply waits for its caller to take it, so one that stopped reading holds no other write.
const REPLY_WAIT: Duration = Duration::from_secs(5);

struct Caller {
    stream: UnixStream,
    received: Vec<u8>,
}

/// What a read of a caller's socket left.
enum Received {
    Waiting,
    Request,
    Gone,
}

impl Caller {
    fn read(&mut self) -> Received {
        let mut chunk = vec![0; 65536];
        loop {
            match self.stream.read(&mut chunk) {
                Ok(0) => return Received::Gone,
                Ok(count) => {
                    self.received.extend_from_slice(&chunk[..count]);
                    if chunk[..count].contains(&b'\n') {
                        return Received::Request;
                    }
                    if self.received.len() > LONGEST_REQUEST {
                        return Received::Gone;
                    }
                }
                Err(error) if error.kind() == io::ErrorKind::WouldBlock => {
                    return Received::Waiting;
                }
                Err(error) if error.kind() == io::ErrorKind::Interrupted => {}
                Err(_) => return Received::Gone,
            }
        }
    }

    fn reply(self, reply: &impl Serialize) {
        // SAFETY: `into_raw_fd` gives up the descriptor, which the std stream alone then owns
        let mut stream = unsafe { StdStream::from_raw_fd(self.stream.into_raw_fd()) };
        let mut line = serde_json::to_vec(reply).expect("a reply serializes");
        line.push(b'\n');
        let sent = stream
            .set_nonblocking(false)
            .and_then(|()| stream.set_write_timeout(Some(REPLY_WAIT)))
            .and_then(|()| stream.write_all(&line));
        if let Err(error) = sent {
            eprintln!("starpulse-writer: a caller left before its reply: {error}");
        }
    }
}

/// The requests read and still to read.
struct Requests {
    poll: Poll,
    events: Events,
    listening: UnixListener,
    callers: HashMap<Token, Caller>,
    queue: VecDeque<Queued<Caller>>,
    next: usize,
    stopping: bool,
}

impl Requests {
    fn new(listening: StdListener, stops: &[RawFd]) -> io::Result<Self> {
        listening.set_nonblocking(true)?;
        let mut listening = UnixListener::from_std(listening);
        let poll = Poll::new()?;
        for stop in stops {
            poll.registry()
                .register(&mut SourceFd(stop), STOP, Interest::READABLE)?;
        }
        poll.registry()
            .register(&mut listening, LISTENING, Interest::READABLE)?;
        Ok(Self {
            poll,
            events: Events::with_capacity(128),
            listening,
            callers: HashMap::new(),
            queue: VecDeque::new(),
            next: LISTENING.0 + 1,
            stopping: false,
        })
    }

    /// Read what callers have sent, waiting up to `wait` for any; a stopping writer reads no more.
    fn receive(&mut self, wait: Option<Duration>) -> io::Result<()> {
        if self.stopping {
            return Ok(());
        }
        if let Err(error) = self.poll.poll(&mut self.events, wait) {
            if error.kind() == io::ErrorKind::Interrupted {
                return Ok(());
            }
            return Err(error);
        }
        let ready: Vec<Token> = self.events.iter().map(Event::token).collect();
        for token in ready {
            match token {
                STOP => {
                    self.stopping = true;
                    break;
                }
                LISTENING => self.accept()?,
                token => self.hear(token)?,
            }
        }
        Ok(())
    }

    /// Take in each caller waiting to connect, with what it has already sent, so a batch finds it.
    fn accept(&mut self) -> io::Result<()> {
        loop {
            match self.listening.accept() {
                Ok((mut stream, _)) => {
                    let token = Token(self.next);
                    self.next += 1;
                    self.poll
                        .registry()
                        .register(&mut stream, token, Interest::READABLE)?;
                    let received = Vec::new();
                    self.callers.insert(token, Caller { stream, received });
                    self.hear(token)?;
                }
                Err(error) if error.kind() == io::ErrorKind::WouldBlock => return Ok(()),
                Err(error) if error.kind() == io::ErrorKind::Interrupted => {}
                Err(error) => return Err(error),
            }
        }
    }

    /// Read the caller `token` names and queue the write it has finished sending; one that names none is answered now.
    fn hear(&mut self, token: Token) -> io::Result<()> {
        let Some(caller) = self.callers.get_mut(&token) else {
            return Ok(());
        };
        let read = caller.read();
        if matches!(read, Received::Waiting) {
            return Ok(());
        }
        let Some(mut caller) = self.callers.remove(&token) else {
            return Ok(());
        };
        self.poll.registry().deregister(&mut caller.stream)?;
        if matches!(read, Received::Request) {
            match Write::parse(&caller.received) {
                Ok(write) => self.queue.push_back(Queued {
                    caller,
                    write,
                    arrived: Instant::now(),
                    judgement: None,
                    moves: 0,
                }),
                Err(reason) => caller.reply(&Answer::refused(reason)),
            }
        }
        Ok(())
    }

    /// The write that has waited longest, after reading what has arrived when none does.
    fn waiting(&mut self) -> io::Result<Option<Queued<Caller>>> {
        if self.queue.is_empty() {
            self.receive(Some(Duration::ZERO))?;
        }
        // one still to be judged waits for the next batch: judging it now would lengthen this one's hold
        Ok(self.queue.pop_front_if(|queued| queued.ready()))
    }

    /// Judge each write that waits unjudged, while no batch holds the write lock.
    fn judge(&mut self, store: &mut Store) {
        for queued in &mut self.queue {
            if queued.judgement.is_none() {
                queued.judgement = store.judge(&queued.write);
            }
        }
    }
}

/// Answer the callers of `listening` until one of the `stops` descriptors turns readable. A stop commits and answers what
/// has been read, tells each caller still sending to send again, and leaves the rest in the socket's backlog for the
/// writer that comes next.
pub fn serve(store: &mut Store, listening: StdListener, stops: &[RawFd]) -> io::Result<()> {
    let mut requests = Requests::new(listening, stops)?;
    loop {
        // block for a request only while none waits
        requests.receive((!requests.queue.is_empty()).then_some(Duration::ZERO))?;
        requests.judge(store);
        if let Some(first) = requests.queue.pop_front() {
            let batch = store.batch(first, || requests.waiting())?;
            if let Some(moved) = batch.moved {
                requests.queue.push_front(moved);
            }
            for done in batch.done {
                let (caller, answer) = done.answer();
                caller.reply(&answer);
            }
        }
        if requests.stopping && requests.queue.is_empty() {
            for caller in requests.callers.into_values() {
                caller.reply(&Reply::Resend(true));
            }
            return Ok(());
        }
    }
}
