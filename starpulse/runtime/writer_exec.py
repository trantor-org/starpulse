"""`starpulse worker writer`: check the store its config names and become the writer program (`rust/writer`), which
keeps this process's pid, its stdin pipe from `serve` and the socket `serve` handed it. A Python entry, so a release
from before the writer refuses the command as it would any unknown worker."""

import os
import sys
from pathlib import Path
from typing import NoReturn

from starpulse.event_log.event_log import EventLog
from starpulse.event_log.location import database_url
from starpulse.runtime.config import discover, load

#: The program's name, installed beside the interpreter.
PROGRAM = "starpulse-writer"


def run(named: Path | None) -> NoReturn:
    """Replace this process with the writer of the store `named` config (or the discovered one) keeps. Raises for a store
    that no `starpulse migrate` made."""
    path = discover(named)
    log = EventLog(database_url(load(path).database_url, path.parent if path else Path.cwd()))
    assert log.engine  # refuses a store that is not migrated, which the program would not tell apart
    log.close()
    assert log.file, "the writer needs a store on disk"
    program = Path(sys.executable).with_name(PROGRAM)
    os.execv(program, [str(program), log.file])
