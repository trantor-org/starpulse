"""What the lines of a Cursor Agent transcript say, read on the machine of its session's account through that account's
adapter; StarPulse opens none on its own disk.

Cursor Agent writes one transcript per conversation, ``<projects>/<project-slug>/agent-transcripts/<id>/<id>.jsonl``,
closing each turn with a ``turn_ended`` entry. It keeps no per-process registry, so a conversation counts as running
while its transcript is still being written: a turn with heavy tool use can run minutes between writes, so the window is
generous.
"""

import json
import re
from collections.abc import Sequence

__all__ = ["LIVE_WINDOW_S", "SESSION_ID", "TAIL_BYTES", "closed"]

SESSION_ID = re.compile(r"[\w-]+")
TAIL_BYTES = 64 * 1024
#: How long a transcript may go unwritten and still count as its conversation running: a tool-heavy turn can run
#: minutes between writes, so this is generous rather than tight.
LIVE_WINDOW_S = 600.0


def closed(lines: Sequence[str]) -> bool:
    """Whether the last record among a transcript's ``lines`` closes a turn."""
    for line in reversed(lines):
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        return isinstance(entry, dict) and entry.get("type") == "turn_ended"
    return False
