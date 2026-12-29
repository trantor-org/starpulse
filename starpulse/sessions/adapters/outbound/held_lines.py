"""The first line of a session on an account's machine, kept here until that session registers its inbox.

That machine runs no StarPulse command to post it, so StarPulse writes it there through the account's route once the
session's hooks post the inbox's address. One the route cannot write goes to the session's queue, which delivers until
the inbox takes it: a session that never got its line may register no second time.
"""

import json
import logging
import os
import secrets
from collections.abc import Callable, Mapping
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path

from starpulse.contracts.values.store_values import SessionReport
from starpulse.sessions.adapters.outbound.claude_code.notify import attested, post_inbox_through
from starpulse.sessions.ports.multiplexer import Multiplexer, MultiplexerError

logger = logging.getLogger(__name__)


def _kept(folder: Path, session: str) -> Path:
    return folder / f"{Path(session).name}.held"  # the id arrives in a post, so never as a path


def write_private(file: Path, text: str) -> Path:
    """Write `text` to `file`, readable by its owner alone, making its folder theirs alone; answer `file`."""
    file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with os.fdopen(os.open(file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as handle:
        handle.write(text)
    return file


def hold(folder: Path, harness: str, account: str, session: str, line: str) -> None:
    """Keep `line` for `session`, on the account of `harness` named `account`, in an owner-only file of `folder`."""
    write_private(_kept(folder, session), json.dumps({"harness": harness, "account": account, "line": line}))


def drop(folder: Path, session: str) -> None:
    """Forget the line held for `session`, which did not start."""
    _kept(folder, session).unlink(missing_ok=True)


def hand(
    folder: Path,
    adapters: Mapping[tuple[str, str], Multiplexer],
    session: str,
    socket: str,
    token: str,
    queue: Callable[[str, str], bool],
) -> bool:
    """Write the line held for `session` into the inbox on `socket` behind `token`; True when one was written. One the
    route refuses goes to `queue`, and is kept for the next registration when that does not take it."""
    kept = _kept(folder, session)
    taken = kept.with_suffix(f".{secrets.token_hex(4)}.handing")  # an overlapping registration claims under its own
    try:
        kept.rename(taken)  # one of two registrations arriving together hands it
    except FileNotFoundError:
        return False
    held = json.loads(taken.read_text())
    if not (route := adapters.get((held["harness"], held["account"]))):
        logger.warning("session %s was not handed its line: no adapter reaches account %s", session, held["account"])
    else:
        try:
            post_inbox_through(route, socket, token, attested(held["line"]))
        except (MultiplexerError, OSError) as error:
            logger.warning("session %s was not handed its line: %s", session, error)
            if not kept.exists() and queue(session, held["line"]):
                taken.unlink()
                return False
        else:
            taken.unlink()
            return True
    with suppress(FileExistsError):  # a newer line was held meanwhile, and is the one to hand
        os.link(taken, kept)
    taken.unlink()
    return False


def registration(
    record: Callable[[str, str, str, str, bool], None],
    hand_line: Callable[[str, str, str], bool],
    report: Callable[[str, str, datetime, bool], None],
) -> Callable[[str, str, str, str, bool], None]:
    """What a session's posted inbox does: `record` keeps it, and a session then handed its first line has opened."""

    def register(session: str, socket: str, token: str, cwd: str, turn_ended: bool) -> None:
        record(session, socket, token, cwd, turn_ended)
        if hand_line(session, socket, token):
            report(session, SessionReport.OPENED, datetime.now(UTC), False)

    return register
