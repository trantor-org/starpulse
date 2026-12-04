"""The interpreter `serve` starts its processes on, and the directory a re-executed `serve` runs from.

`serve` is started through a path that names a release by a symlink (`current/.venv/bin/starpulse`). The interpreter
beside that script is reached through the same symlink, so it is the release the link names *now*: a process started
on it, and a `serve` that re-executes on it, run the release a deploy moved the link to, where `sys.executable` is
fixed to the release `serve` itself started in.
"""

import os
import sys
from pathlib import Path


def interpreter(argv0: str | None = None, executable: str | None = None) -> str:
    """The `python` beside the script `serve` was started by, else the interpreter running now.

    The path is made absolute but never resolved, so a symlink in it is followed again each time it is used."""
    beside = Path(os.path.abspath(argv0 or sys.argv[0])).parent / "python"
    return str(beside) if beside.is_file() else executable or sys.executable


def workdir(python: str) -> Path | None:
    """The release directory to run `python` from: the one holding its virtual environment, else None.

    Only a `serve` already in a release, a directory holding a venv of that name, moves: one started elsewhere (a tool
    install, `init` in a directory of its own) keeps its directory, where its relative config and history are."""
    path = Path(python)
    venv = path.parents[1] if path.parent.name == "bin" else None
    if venv is None or not (venv / "pyvenv.cfg").is_file() or not Path(venv.name, "pyvenv.cfg").is_file():
        return None
    return venv.parent


def exec_self() -> None:
    """Replace this process with `serve` on the interpreter now behind the launcher, in that release's directory.

    The release then current is the directory the relative config path resolves against."""
    python = interpreter()
    directory = workdir(python)
    if directory is not None:
        os.chdir(directory)
    os.execv(python, [python, *sys.orig_argv[1:]])
