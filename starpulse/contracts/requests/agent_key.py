"""The key a launched session carries, by which the server knows an agent from everyone else.

A key is `<harness>:<session>.<mac>`, signed with a secret the server keeps beside its store, so it lasts as long as
the secret does and replacing it revokes every key. Every `serve` of one store shares the secret, and a server of another
store refuses the key. A request with no key is not an agent's."""

import contextlib
import functools
import hashlib
import hmac
import os
import secrets
from collections.abc import Mapping
from pathlib import Path
from typing import Final

__all__ = ["HEADER", "SECRET_FILE_VARIABLE", "VARIABLE", "Forged", "keep_secret", "mint", "named_by"]

#: The request header a session sends its key in.
HEADER: Final = "X-StarPulse-Agent-Key"
#: The variable a launched session holds its key in.
VARIABLE: Final = "STARPULSE_AGENT_KEY"
#: The variable that names the secret to the server's own processes.
SECRET_FILE_VARIABLE: Final = "STARPULSE_AGENT_SECRET_FILE"


class Forged(Exception):
    """A key this server did not sign."""


def keep_secret(path: Path) -> None:
    """Make the secret at `path` if there is none, and name it to this process and those it starts. A server is no
    session, so a key it inherited from the shell that started it is dropped: it would sign the server's own calls."""
    os.environ.pop(VARIABLE, None)
    with contextlib.suppress(FileExistsError):
        made = path.with_name(f"{path.name}.{os.getpid()}")
        with open(os.open(made, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as file:
            file.write(secrets.token_hex(32))
        try:
            os.link(made, path)  # whole or not at all, and the first server to make one wins
        finally:
            made.unlink()
    os.environ[SECRET_FILE_VARIABLE] = str(path)


@functools.cache
def _read(path: str) -> bytes:
    """The secret at `path`, read once: a server checks keys on its event loop."""
    return Path(path).read_bytes().strip()


def _secret(environ: Mapping[str, str]) -> bytes | None:
    return _read(path) if (path := environ.get(SECRET_FILE_VARIABLE)) else None


def _mac(secret: bytes, writer: str) -> str:
    return hmac.new(secret, writer.encode(), hashlib.sha256).hexdigest()[:32]


def mint(writer: str, environ: Mapping[str, str] = os.environ) -> str | None:
    """The key of the session `writer` names (`<harness>:<session>`); None where no server keeps a secret."""
    if (secret := _secret(environ)) is None:
        return None
    return f"{writer}.{_mac(secret, writer)}"


def named_by(key: str, environ: Mapping[str, str] = os.environ) -> str:
    """The writer `key` names. Raises `Forged` for a key this server did not sign: text that is no key, another store's
    key, one of a replaced secret, and any key on a server that keeps no secret."""
    writer, _, mac = key.rpartition(".")
    secret = _secret(environ)
    if not (writer and secret and hmac.compare_digest(mac.encode(), _mac(secret, writer).encode())):
        raise Forged
    return writer
