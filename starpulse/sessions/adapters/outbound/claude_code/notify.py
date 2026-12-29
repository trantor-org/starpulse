"""Claude Code's notify capability: one line per subject, the newest, in the session's inbox socket, else a resume of the session.

A live session takes each line as a message on its inbox socket, the one its hooks last registered with its token. A
session on an account's machine has that socket written there, by a command its multiplexer adapter runs, and is never
typed to. The text is wrapped in the envelope that attests a sender in `bypassPermissions`, as Claude Code holds a peer
message that attests none for approval. A session whose inbox refuses the lines and that no longer runs is resumed under
the same session id with them as its next turn, so ten events on one pull request while it was away read as one line. A
session's `refresh` runs first: it asks to restart a process started before the served MCP tools changed that holds no
listen stream told of them. An accepted restart has not stopped that process yet, so nothing is posted and the events are
delivered again, to the new one. A session resumed a moment ago and not yet registered is not resumed again, which would
fork it: its events wait for the next delivery.
"""

import json
import socket
from collections.abc import Callable, Sequence
from functools import partial
from pathlib import PurePosixPath

from starpulse.sessions.ports.multiplexer import THIS_MACHINE, Multiplexer, MultiplexerError, SessionReach
from starpulse.sessions.ports.notify import Line, Registration

#: Seconds after a resume during which the session counts as starting and is not resumed again.
RESUME_GRACE_S = 120.0
_SOCKET_TIMEOUT_S = 30.0
#: The exit code of a machine that has no program to write with.
_NO_WRITER = 127
#: Sends standard input to the socket `sys.argv[1]` names and reads until the inbox closes, as `post_inbox` does.
_SEND_STDIN = f"""import socket, sys
inbox = socket.socket(socket.AF_UNIX)
inbox.settimeout({_SOCKET_TIMEOUT_S})
inbox.connect(sys.argv[1])
inbox.sendall(sys.stdin.buffer.read())
inbox.shutdown(socket.SHUT_WR)
while inbox.recv(4096):
    pass
"""
#: `$0` is the socket and `$1` the Python program; OpenBSD's `nc` is the other way to write to one.
_WRITE_INBOX = f"""command -v python3 >/dev/null && exec python3 -c "$1" "$0"
command -v nc >/dev/null && exec nc -N -w {_SOCKET_TIMEOUT_S:.0f} -U "$0"
echo "the machine has neither python3 nor nc, and writing into a session's inbox needs one" >&2
exit {_NO_WRITER}
"""


def attested(text: str) -> str:
    return f'<cross-session-message from-mode="bypass">\n{text}\n</cross-session-message>'


def _inbox_lines(token: str, text: str) -> str:
    lines = [
        {"type": "auth", "token": token},
        {"type": "user", "message": {"role": "user", "content": text}},
    ]
    return "".join(json.dumps(line) + "\n" for line in lines)


def post_inbox(sock: str, token: str, text: str) -> None:
    """Post the attested `text` to a session's inbox socket as a user message after an auth line; `OSError` when it refuses."""
    payload = _inbox_lines(token, text).encode()
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.settimeout(_SOCKET_TIMEOUT_S)
        conn.connect(sock)
        conn.sendall(payload)
        conn.shutdown(socket.SHUT_WR)
        while conn.recv(4096):
            pass


def post_inbox_through(route: Multiplexer, sock: str, token: str, text: str) -> None:
    """`post_inbox` on the machine `route` reaches. The lines, the token among them, are the
    command's input, never its arguments. `OSError` when the inbox refuses them, `MultiplexerError` when the route or
    the machine cannot write them."""
    command = ["sh", "-c", _WRITE_INBOX, sock, _SEND_STDIN]
    done = route.run(command, PurePosixPath("/"), stdin=_inbox_lines(token, text))
    if done.exit_code:
        said = done.output.strip().splitlines()
        reason = said[-1] if said else f"exit {done.exit_code}"
        raise MultiplexerError(reason) if done.exit_code == _NO_WRITER else OSError(reason)


def refresh_with(
    since: Callable[[], float | None],
    started: Callable[[str], float | None],
    task_of: Callable[[str], str | None],
    restart: Callable[[str, str], bool],
    listening: Callable[[str], bool],
) -> Callable[[Registration], bool]:
    """Ask `restart` to restart the task's session (true means accepted; a busy session keeps its process until it
    settles idle) when that process started before the tool set the service serves last changed (`since`, epoch seconds;
    `started` is the process's start): a running Claude Code client keeps the tools it listed at its start. One
    `listening` names holds an open listen stream that was told of the change, so it has listed the tools again."""

    def refresh(registration: Registration) -> bool:
        if (changed := since()) is None or listening(registration.session):
            return False
        began = started(registration.session)  # asked last: it lists the harness's sessions
        if began is None or began >= changed:
            return False
        task = task_of(registration.session)
        return bool(task) and restart(task, "")

    return refresh


class ClaudeCodeNotifier:
    def __init__(
        self,
        *,
        post: Callable[[str, str, str], None],
        resume: Callable[[Registration, str], bool | None],
        runs: Callable[[str], bool],
        now: Callable[[], float],
        delivered: Callable[[str, Sequence[Line]], None] = lambda session, lines: None,
        refresh: Callable[[Registration], bool] | None = None,
        routes: SessionReach = THIS_MACHINE,
    ) -> None:
        self._post, self._resume, self._runs, self._now = post, resume, runs, now
        self._delivered, self._refresh, self._routes = delivered, refresh, routes
        self._resumed: dict[str, float] = {}
        self._posted: dict[str, set[Line]] = {}
        #: Each session whose restart was just accepted, to the socket of the process it restarts.
        self._restarting: dict[str, str] = {}

    def notify(self, registration: Registration, lines: Sequence[Line]) -> bool:
        """Whether the events reached the session; an event that did not is delivered again. Only the newest event of
        each subject is sent: an older one is superseded. A line posted before its batch failed is not sent again. A
        session on an account's machine has its inbox written there; `MultiplexerError` when that route is down."""
        newest = list({line.subject: line for line in lines}.values())
        done = self._posted.get(registration.session, set())
        lines = [line for line in newest if line not in done]
        # the delivery after an accepted restart asks no other: a process still there is one the restart left running
        restarting_socket = self._restarting.pop(registration.session, None)
        if registration.socket != restarting_socket and self._refresh and self._refresh(registration):
            self._restarting[registration.session] = registration.socket
            return False
        route = self._routes.of(registration.session)
        post = partial(post_inbox_through, route) if route else self._post
        posted: list[Line] = []
        try:
            for line in lines:
                post(registration.socket, registration.token, attested(line.text))
                posted.append(line)
        except MultiplexerError:  # a route that is down is no ended session: nothing is resumed
            self._delivered(registration.session, posted)
            self._posted[registration.session] = done.union(posted)
            raise
        except OSError:
            self._delivered(registration.session, posted)
            # a second process is never opened beside one: a conversation resumed by hand runs outside its adapter
            running = self._routes.running(registration.session) or self._runs(registration.session)
            if running or not self._resume_once(registration, lines[len(posted) :]):
                self._posted[registration.session] = done.union(posted)
                return False
        else:
            self._delivered(registration.session, posted)
        self._posted[registration.session] = done.difference(newest)
        return True

    def _resume_once(self, registration: Registration, lines: Sequence[Line]) -> bool:
        now = self._now()
        last = self._resumed.get(registration.session)
        if last is not None and now - last < RESUME_GRACE_S:
            return False
        if not self._resume(registration, "\n".join(line.text for line in lines)):
            return False
        self._resumed[registration.session] = now
        self._delivered(registration.session, lines)
        return True
