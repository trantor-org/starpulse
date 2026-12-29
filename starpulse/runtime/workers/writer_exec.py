"""`starpulse worker writer`: check the store its config names and become the writer program (`event_log/writer/program`), which
keeps this process's pid, its stdin pipe from `serve` and the socket `serve` handed it. A Python entry, so a release
from before the writer refuses the command as it would any unknown worker."""

import json
import os
import sys
from pathlib import Path
from typing import NoReturn

from starpulse.bridge.following.durable import relay_declaration
from starpulse.event_log.database.location import database_url
from starpulse.event_log.log.event_log import EventLog
from starpulse.runtime.config.loading import discover, load

#: The program's name, installed beside the interpreter.
PROGRAM = "starpulse-writer"
#: Tells the program where to publish the outbox (`event_log/writer/program`'s `relay`).
RELAY_ENV = "STARPULSE_WRITER_RELAY"


def run(named: Path | None) -> NoReturn:
    """Replace this process with the writer of the store `named` config (or the discovered one) keeps. Raises for a store
    that no `starpulse migrate` made."""
    path = discover(named)
    config = load(path)
    log = EventLog(database_url(config.database_url, path.parent if path else Path.cwd()))
    assert log.engine  # refuses a store that is not migrated, which the program would not tell apart
    log.close()
    assert log.file, "the writer needs a store on disk"
    url = f"nats://127.0.0.1:{config.bridge.port}"
    os.environ[RELAY_ENV] = json.dumps(relay_declaration(url, config.bridge.board))
    program = Path(sys.executable).with_name(PROGRAM)
    os.execv(program, [str(program), log.file])
