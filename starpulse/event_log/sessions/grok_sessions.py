"""What Grok Build writes of its sessions, under ``<GROK_HOME>/agent-host``, read on the machine of a session's account
through that account's adapter; StarPulse opens none on its own disk.

``sessions/<id>/`` is a session's folder, written as it goes: it holds ``grok-started-run`` while a turn runs and
``grok-last-active-at`` from its first. The transcript, ``projects/<slug>/agent-transcripts/<id>/<id>.jsonl``, cannot
tell a running turn: Grok writes it only for a session with hooks, a whole turn once it has ended, and closes none. A
helper's, ``subagents/<helper>.jsonl`` beside it, ends in the ``turn_ended`` line Cursor's transcripts do.
"""

__all__ = ["RUNNING", "STARTED"]

#: The file a session's folder holds while one of its turns runs.
RUNNING = "grok-started-run"
#: The file naming when the session last began or ended a turn.
STARTED = "grok-last-active-at"
