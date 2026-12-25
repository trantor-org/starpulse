"""Whether a `starpulse.toml` change needs `serve` itself restarted, which `starpulse restart-needed OLD NEW` prints.

A `starpulse reload` replaces every child and re-executes `serve`, so it reads no code and no config to decide what to
replace. It cannot move what `serve` holds across a re-exec: the listening socket and its certificate, and the sockets it
binds for the contexts child. A change to one of those in the file needs the service restarted, which `restarts_serve` says.
"""

import argparse
import json
import tomllib
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from starpulse.runtime.config import _KEYS

__all__ = ["restarts_serve"]

#: The keys `serve` alone reads: each child's memory limit and its refresh token,
#: and the certificate it wraps the shared listening socket in, which a hot swap behind that socket cannot change.
#: `database_url` too: `reload` finds the running serve by a state file beside the store, so a new store hides it.
_SERVE_KEYS = frozenset(
    {
        "database_url",
        "host",
        "port",
        "tls_cert",
        "tls_key",
        "github_token_env",
        "webhook_producer",
        "webhook_token_env",
        "worker_memory",
        "bridge",
    }
)


def restarts_serve(old: Mapping[str, object], new: Mapping[str, object]) -> bool:
    """Whether a change from the `old` to the `new` raw `starpulse.toml` needs `serve` itself restarted.

    True when a changed key is one only `serve` reads or one the config does not name. Any other change is applied by the
    reload's replacing every child. An adapter's `host` and `port` are no key of this file (they are the adapter's row,
    and `serve` binds the sockets it holds for them), so moving one needs `serve` restarted by hand."""
    changed = {key for key in old.keys() | new.keys() if old.get(key) != new.get(key)}
    return any(key in _SERVE_KEYS or key not in _KEYS for key in changed)


def _toml(path: str) -> dict[str, Any]:
    try:
        return tomllib.loads(Path(path).read_text())
    except (OSError, ValueError) as exc:
        raise argparse.ArgumentTypeError(f"{path}: {exc}") from exc


def main(argv: list[str] | None = None) -> int:
    """`starpulse restart-needed OLD NEW`: print `{"restart": bool}`; a file it cannot read is a usage error."""
    parser = argparse.ArgumentParser(
        prog="starpulse restart-needed", description="print whether a starpulse.toml change needs serve restarted"
    )
    parser.add_argument("old", type=_toml, help="the starpulse.toml before the change")
    parser.add_argument("new", type=_toml, help="the starpulse.toml after it")
    args = parser.parse_args(argv)
    print(json.dumps({"restart": restarts_serve(args.old, args.new)}))
    return 0


class ReloadError(RuntimeError):
    """A reload could not replace every child; the children it did not end keep running."""
