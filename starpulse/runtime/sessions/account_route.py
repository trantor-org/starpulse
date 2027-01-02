"""`starpulse init` as the command line runs it: wired with the adapter that reaches each account's machine, which
only the runtime may name."""

from pathlib import Path

from starpulse.cli.setup import init as cli_init
from starpulse.runtime.config.loading import AccountFile
from starpulse.runtime.sessions import account_check
from starpulse.sessions.adapters.outbound.multiplexer_herdr import HerdrMultiplexer
from starpulse.sessions.adapters.outbound.multiplexer_ssh import SshMultiplexer
from starpulse.sessions.ports.multiplexer import Multiplexer
from starpulse.ssh import KNOWN_HOSTS


def route(account: AccountFile, folder: Path) -> Multiplexer:
    """The adapter that reaches `account`'s machine; its relative paths are from `folder`, the settings file's."""
    if account.adapter == "herdr":
        return HerdrMultiplexer(folder / Path(account.socket_path).expanduser())
    key = folder / Path(account.ssh_key).expanduser() if account.ssh_key else None
    return SshMultiplexer(
        account.ssh_host, user=account.ssh_user, port=account.ssh_port, key=key, known_hosts=folder / KNOWN_HOSTS
    )


def init(argv: list[str]) -> int:
    return cli_init.main(argv, route, account_check.check)
