//! `starpulse-writer <store file>`: the program `starpulse worker writer` becomes, on the socket `serve` holds for it.
//!
//! It stops on `SIGTERM`, and, supervised, when its stdin pipe from `serve` closes, which `serve` dying by any signal
//! does. `starpulse-writer --judge` answers one policy request on stdin and ends, for the rules' parity tests.

#[cfg(unix)]
fn main() -> Result<(), Box<dyn std::error::Error>> {
    unix::run()
}

/// `serve` hands its sockets down as descriptors, which only Unix does, so elsewhere the program only says so and
/// StarPulse still installs.
#[cfg(not(unix))]
fn main() {
    eprintln!("starpulse-writer runs on Unix alone");
    std::process::exit(1);
}

#[cfg(unix)]
mod unix {
    use std::env;
    use std::error::Error;
    use std::fs::File;
    use std::io::{self, Write};
    use std::os::fd::{AsRawFd, FromRawFd, RawFd};
    use std::os::unix::net::{UnixListener, UnixStream};
    use std::path::PathBuf;
    use std::sync::Arc;
    use std::sync::atomic::AtomicBool;

    use signal_hook::consts::{SIGHUP, SIGINT, SIGTERM, SIGUSR2};
    use starpulse_writer::{Relay, Store, judge, serve};

    /// Names the descriptor of the socket `serve` holds (`starpulse.runtime.supervising.hold.WRITER_FD_ENV`).
    const LISTEN_FD_ENV: &str = "STARPULSE_WRITER_FD";
    const SUPERVISED_ENV: &str = "STARPULSE_SUPERVISED";
    /// Names the pipe a reload hears this writer serve on (`starpulse.runtime.supervising.hold.READY_FD_ENV`).
    const READY_FD_ENV: &str = "STARPULSE_READY_FD";
    /// Where to publish the outbox (`starpulse.runtime.workers.writer_exec.RELAY_ENV`); without it nothing is published.
    const RELAY_ENV: &str = "STARPULSE_WRITER_RELAY";

    pub fn run() -> Result<(), Box<dyn Error>> {
        let database = PathBuf::from(
            env::args_os()
                .nth(1)
                .ok_or("usage: starpulse-writer <store file> | --judge")?,
        );
        if database.as_os_str() == "--judge" {
            println!("{}", judge(&io::read_to_string(io::stdin())?)?);
            return Ok(());
        }
        let handed: RawFd = env::var(LISTEN_FD_ENV)
            .map_err(|_| "`serve` starts the writer and hands it its socket")?
            .parse()?;
        // SAFETY: `serve` hands this process the descriptor, which nothing else in it uses
        let listening = unsafe { UnixListener::from_raw_fd(handed) };
        listening.local_addr()?; // not a socket: fail before taking a write
        let ready: Option<RawFd> = env::var(READY_FD_ENV).ok().and_then(|fd| fd.parse().ok());
        // SAFETY: `starpulse worker writer` leaves this descriptor open for this process alone
        let ready = ready.map(|fd| unsafe { File::from_raw_fd(fd) });

        let (stop, raise) = UnixStream::pair()?;
        for signal in [SIGTERM, SIGINT] {
            signal_hook::low_level::pipe::register(signal, raise.try_clone()?)?;
        }
        // a worker's reload and memory snapshot signals end nothing here
        for signal in [SIGHUP, SIGUSR2] {
            signal_hook::flag::register(signal, Arc::new(AtomicBool::new(false)))?;
        }
        let mut stops = vec![stop.as_raw_fd()];
        if env::var_os(SUPERVISED_ENV).is_some() {
            stops.push(0);
        }

        let relay = env::var(RELAY_ENV).ok();
        let relay: Option<Relay> = relay
            .map(|named| serde_json::from_str(&named))
            .transpose()?;
        let mut store = Store::open(&database)?;
        if let Some(mut ready) = ready {
            // `hold.SERVED`; an older `serve` closed its end after the first message, which stops nothing here
            let _ = ready.write_all(b"\0");
        }
        let relayed = relay.map(|relay| (relay, database.as_path()));
        serve(&mut store, listening, &stops, relayed)?;
        Ok(())
    }
}
