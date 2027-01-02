"""Where the Page API listens: the options, the socket a parent hands over and the one bound from them."""

import argparse
import logging
import os
import socket
import stat
import tempfile
from collections.abc import Mapping, MutableMapping
from pathlib import Path

from starpulse.runtime.config.loading import Config
from starpulse.runtime.supervising.hold import LISTEN_FD_ENV
from starpulse.views.model.backlog import BACKLOG

logger = logging.getLogger(__name__)


#: The first file descriptor a service manager passes (`sd_listen_fds(3)`): 0, 1 and 2 are stdio.
_LISTEN_FDS_START = 3


def inherited_socket(environ: Mapping[str, str]) -> socket.socket | None:
    """The listening socket passed in, or `None` to bind `--host` and `--port`.

    A `serve` hands its Page API child, and its own next image when it re-executes, the descriptor `LISTEN_FD_ENV`
    names. Otherwise the service manager's `sd_listen_fds` protocol: `LISTEN_PID` names this process and `LISTEN_FDS`
    counts the sockets, from fd 3. A socket passed to another process, as a child of the unit's would see, is not ours.
    """
    if (handed := environ.get(LISTEN_FD_ENV)) is not None:
        try:
            if not stat.S_ISSOCK(os.fstat(int(handed)).st_mode):
                raise ValueError(f"{LISTEN_FD_ENV}={handed} is not a socket")
        except OSError as exc:
            raise ValueError(f"{LISTEN_FD_ENV}={handed} is not a socket: {exc.strerror}") from exc
        os.set_inheritable(int(handed), False)  # the workers this process starts must not keep it open
        return socket.socket(fileno=int(handed))
    if environ.get("LISTEN_PID") != str(os.getpid()):
        return None
    count = int(environ.get("LISTEN_FDS", "0"))
    if count > 1:
        raise ValueError(f"the service manager passed {count} sockets; serve takes one")
    if count < 1:
        return None
    os.set_inheritable(_LISTEN_FDS_START, False)  # the unit's other processes must not keep it open
    return socket.socket(fileno=_LISTEN_FDS_START)


def listen_options(parser: argparse.ArgumentParser) -> None:
    """Add what the API listens on and draws, to the `serve` and `api` command lines."""
    parser.add_argument(
        "--host",
        help="the address to listen on; default the config's `host`, else 127.0.0.1, which answers this machine only; "
        "0.0.0.0 answers the network",
    )
    parser.add_argument("--port", type=int, help="the port to listen on; default the config's `port`, else 8766")


def resolve_listen(args: argparse.Namespace, config: Config) -> None:
    """Fill each listen option no flag gave from `config`, whose own defaults are today's."""
    for option in ("host", "port"):
        if getattr(args, option) is None:
            setattr(args, option, getattr(config, option))


def listen(parser: argparse.ArgumentParser, args: argparse.Namespace) -> socket.socket:
    """Bind `--host` and `--port`, exiting with the reason when something holds them."""
    try:
        return socket.create_server((args.host, args.port), backlog=BACKLOG)
    except OSError as exc:
        # the errno's own text: `create_server` appends the address the line already names
        reason = os.strerror(exc.errno) if exc.errno and exc.errno > 0 else exc.strerror
        parser.exit(1, f"cannot listen on {args.host}:{args.port}: {reason}; pass --port to serve elsewhere\n")


def _held(path: Path) -> bool:
    """Whether a live `serve` holds a socket at `path`: one a killed `serve` left refuses the connection."""
    with socket.socket(socket.AF_UNIX) as probe:
        probe.settimeout(1)
        try:
            probe.connect(str(path))
        except TimeoutError, BlockingIOError:  # held, with its backlog full
            return True
        except OSError:
            return False
    return True


def writer_socket(environ: Mapping[str, str], env_name: str, path: Path) -> socket.socket:
    """The socket at `path`, open to this user alone, that `serve` holds for the writer, so a write sent while the writer
    is being replaced waits in its backlog: the one the previous image handed over on the descriptor `env_name` names,
    else one bound now over whatever a `serve` that was killed left there. While another `serve` of this store holds
    `path`, its writer takes this one's writes too, and the socket bound here is one nothing calls."""
    if (handed := environ.get(env_name)) is not None:
        try:
            adopted = socket.socket(fileno=int(handed))
        except OSError, ValueError:
            logger.warning("%s=%s is no socket; binding the writer's instead", env_name, handed)
        else:
            adopted.set_inheritable(False)
            if adopted.getsockname() == str(path) and path.exists():
                return adopted
            adopted.close()
    if _held(path):
        path = Path(tempfile.gettempdir()) / f"starpulse-writer-{os.getpid()}.sock"
    path.unlink(missing_ok=True)
    listening = socket.socket(socket.AF_UNIX)
    listening.bind(str(path))
    os.chmod(path, 0o600)  # before `listen`: until then every connect is refused
    listening.listen(socket.SOMAXCONN)
    return listening


def bound_to(sock: socket.socket, host: str, port: int) -> bool:
    """Whether `sock` is bound to `port` on an address `host` names, a hostname included."""
    address, bound_port = sock.getsockname()[:2]
    try:
        named = {info[4][0] for info in socket.getaddrinfo(host, port, sock.family, socket.SOCK_STREAM)}
    except OSError:
        return False
    return bound_port == port and address in named


def handed_socket(env_name: str) -> socket.socket | None:
    """The socket `serve` handed this child on the descriptor `env_name` names, forgetting the name so a
    process this one starts reads no descriptor it does not hold; `None` when none was handed."""
    if (handed := os.environ.pop(env_name, None)) is None:
        return None
    os.set_inheritable(int(handed), False)
    return socket.socket(fileno=int(handed))


def held_socket(
    environ: MutableMapping[str, str], env_name: str, address: tuple[str, int] | None, what: str
) -> socket.socket | None:
    """The `what` socket `serve` holds for a child: the one the previous image handed over on the descriptor `env_name`
    names when it listens on `address`, else one bound now; `env_name` is forgotten. `address` is None when the config
    names none, which closes a handed socket. `None` too when the address cannot be bound, or has moved since the previous
    image held it, which leaves the child to bind it and retry as it does without `serve` holding it: a child that same
    image started holds the old socket, so it binds the new address itself."""
    if (handed := environ.pop(env_name, None)) is not None:
        try:
            adopted = socket.socket(fileno=int(handed))
        except OSError, ValueError:
            logger.warning("%s=%s is no socket; binding the %s port instead", env_name, handed, what)
        else:
            adopted.set_inheritable(False)
            if address and bound_to(adopted, *address):
                return adopted
            adopted.close()
            return None  # held here with no acceptor, the new address would refuse the child's own bind
    if address is None:
        return None
    host, port = address
    try:
        return socket.create_server(address, backlog=BACKLOG)
    except OSError as exc:
        logger.warning("serve cannot hold the %s port %s:%s: %s", what, host, port, exc.strerror)
        return None
