"""The `SessionStart` hook on a session the built-in starter launches or reopens on StarPulse's own machine: it posts the
session's one line to its inbox and reports it `opened`. It stands until the built-in starter goes.

    python -m starpulse.cli.report.launch_line "Start <task>"
    python -m starpulse.cli.report.launch_line --resumed <file holding the line>

It reads the hook's input on stdin, always exits 0, as a hook that fails would hold the session's turn open, and names
what it could not do on stderr.
"""

import json
import os
import sys
import time
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path

from starpulse.contracts.values.store_values import SessionReport
lazy from starpulse.bridge.following import inbox
lazy from starpulse.cli.ops import verbs

#: A full StarPulse restart takes 16 to 20 s. With the last attempt's wait this stays inside the hook's 45 s.
_RESEND_FOR_S = 30.0


def main(argv: Sequence[str], environ: Mapping[str, str] = os.environ) -> int:
    """Hand a session that started as `argv` expects its line, then report that it opened, again until StarPulse
    answers or `_RESEND_FOR_S` passed."""
    try:
        payload = json.loads(sys.stdin.read() or "{}")
    except ValueError:
        return 0
    resumed = argv[0] == "--resumed"
    started = ("SessionStart", "resume" if resumed else "startup")
    if not isinstance(payload, dict) or (payload.get("hook_event_name"), payload.get("source")) != started:
        return 0
    if not (session := str(payload.get("session_id") or "")):
        return 0
    kept = Path(argv[1]) if resumed else None
    line = kept.read_text() if kept else argv[0]
    if not inbox.post_own(environ, line):
        print(f"session {session} was not handed its line: {line}", file=sys.stderr)
        return 0
    if kept:
        kept.unlink(missing_ok=True)
    at = datetime.now(UTC)
    say = ["session", "report", str(SessionReport.OPENED), "--session", session, "--at", at.isoformat()]
    give_up = time.monotonic() + _RESEND_FOR_S
    while (answer := verbs.execute(say, environ))[0]:
        status, document = answer
        if status != 3 or time.monotonic() >= give_up:  # only an unavailable server may take it later
            print(f"session {session} at {at.timestamp()} open lost: {document['error']}", file=sys.stderr)
            break
        # adr-exempt: retry
        time.sleep(1)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
