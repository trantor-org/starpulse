"""Which prompts the operator typed, for a harness whose transcript does not say, as Cursor's does not.

StarPulse keeps each prompt it puts on a launch or reopen command. Any other prompt a session's hook reports is the
operator's, at the time the hook came, unless it opens with the board's automated notice.

Both are kept in the session registry's folder, so they outlast a restart: what builds a command writes `.sent`, the
server's hook route writes `.typed`, and the task actor's host reads it. A StarPulse, a worktree or a test run with
another folder has its own; one over the same folder shares them.
"""

import hashlib
import os
from pathlib import Path

from starpulse.contracts.tasks.operator_ask import is_automated


def _kept(folder: Path, session: str, kind: str) -> Path:
    return folder / f"{Path(session).name}.{kind}"  # the id arrives in a post, so never as a path


def _write(path: Path, text: str, flags: int) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | flags, 0o600), "w") as handle:
        handle.write(text)


def _digest(prompt: str) -> str:
    return hashlib.sha256(prompt.strip().encode(errors="surrogatepass")).hexdigest()


def sent(folder: Path, session: str, prompt: str) -> None:
    """Keep that StarPulse put `prompt` on a command of `session`; an empty one is none."""
    if prompt:
        _write(_kept(folder, session, "sent"), f"{_digest(prompt)}\n", os.O_APPEND)


def submitted(folder: Path, session: str, prompt: str, at: float) -> None:
    """Note a prompt `session` reports as the operator's at `at`, unless StarPulse put it there."""
    if is_automated(prompt):  # a resume by the board's notifier keeps no `.sent` record
        return
    try:
        own = _kept(folder, session, "sent").read_text().split()
    except FileNotFoundError:
        own = []
    if _digest(prompt) not in own:
        typed = _kept(folder, session, "typed")
        scratch = typed.with_suffix(".typing")
        _write(scratch, str(at), os.O_TRUNC)
        scratch.replace(typed)


def typed_at(folder: Path, session: str, since: float) -> float | None:
    """When the operator last typed a prompt in `session`, None when not after `since`."""
    try:
        at = float(_kept(folder, session, "typed").read_text())
    except FileNotFoundError, ValueError:
        return None
    return at if at > since else None
