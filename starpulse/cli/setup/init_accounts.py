"""The accounts `init` asks for: one list of questions, each with its flag, and the `[[accounts]]` tables they write.

A field left unanswered is left out of its table, so the settings model's own default holds.
"""

import argparse
import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from starpulse.runtime.config.loading import AccountFile


@dataclass(frozen=True)
class Question:
    """One field of an account: asked in a terminal, or given by `flag`."""

    flag: str
    field: str
    prompt: str
    adapter: str | None = None  # asked only of an account reached this way
    type: Callable[[str], Any] = str
    choices: tuple[str, ...] | None = None


NAME = Question("--account", "name", "Account name, such as main (press Enter when there are no more)")
QUESTIONS = (
    Question(
        "--account-harness",
        "harness",
        "Which harness it is, claude-code or cursor (Enter for {harness})",
        choices=("claude-code", "cursor"),
    ),
    Question(
        "--multiplexer",
        "adapter",
        "How StarPulse reaches its machine, herdr or ssh (Enter for neither: StarPulse starts nothing on it)",
        choices=("herdr", "ssh"),
    ),
    Question("--socket-path", "socket_path", "Where herdr's socket goes, such as herdr.sock", adapter="herdr"),
    Question("--ssh-host", "ssh_host", "The machine's host name or address", adapter="ssh"),
    Question("--ssh-user", "ssh_user", "The user to sign in as (Enter for ssh's own default)", adapter="ssh"),
    Question("--ssh-port", "ssh_port", "The SSH port (Enter for 22)", adapter="ssh", type=int),
    Question("--ssh-key", "ssh_key", "The private key file StarPulse signs in with, such as ssh/main", adapter="ssh"),
    Question(
        "--project-dir",
        "project_dir",
        "Where the project is on that machine, an absolute path there (Enter for the same path as here)",
        adapter="ssh",
    ),
    Question(
        "--starpulse-url",
        "starpulse_url",
        "StarPulse's address as that machine reaches it (Enter for http://127.0.0.1:8766)",
    ),
    Question(
        "--usage-meter",
        "usage_meter",
        "Usage meter name; accounts that are one login share it (Enter for none)",
    ),
    Question(
        "--session-limit",
        "session_limit",
        "The most sessions this account runs at once (Enter for no limit of its own)",
        type=int,
    ),
)


class _Answer(argparse.Action):
    """`--account` opens an account; every other account flag answers for the one opened last."""

    def __call__(self, parser: argparse.ArgumentParser, namespace: Any, values: Any, option_string: str | None = None):
        if self.dest == NAME.field:
            namespace.accounts.append({NAME.field: values})
        elif not namespace.accounts:
            parser.error(f"{option_string} follows the {NAME.flag} it describes")
        else:
            namespace.accounts[-1][self.dest] = values


def add_flags(parser: argparse.ArgumentParser) -> None:
    """Each question's flag on `parser`; the answers land in `accounts`."""
    group = parser.add_argument_group("accounts", f"{NAME.flag} NAME, then the flags that describe it; repeat for more")
    parser.set_defaults(accounts=[])
    for question in (NAME, *QUESTIONS):
        group.add_argument(
            question.flag,
            dest=question.field,
            action=_Answer,
            type=question.type,
            choices=question.choices,
            default=argparse.SUPPRESS,
        )


def ask(harness: str) -> list[dict[str, Any]]:
    """The accounts a person at a terminal answers for, until a name is left empty."""
    accounts = []
    while name := input(f"{NAME.prompt}: ").strip():
        answers: dict[str, Any] = {NAME.field: name}
        for question in QUESTIONS:
            if question.adapter and answers.get("adapter") != question.adapter:
                continue
            while value := input(f"{question.prompt.format(harness=harness)}: ").strip():
                try:
                    if question.choices and value not in question.choices:
                        raise ValueError
                    answers[question.field] = question.type(value)
                    break
                except ValueError:
                    print(f"{value!r} is not an answer to this")
        accounts.append(answers)
    return accounts


def read(answers: Sequence[Mapping[str, Any]], harness: str) -> list[AccountFile]:
    """Each answered account as the settings file reads it, of `harness` unless it names another.

    Raises `ValueError` on an answer the settings refuse, or a harness's account named twice.
    """
    accounts = [AccountFile.model_validate({"harness": harness, **answered}) for answered in answers]
    named = [(account.harness, account.name) for account in accounts]
    if len(set(named)) < len(named):
        raise ValueError("an account is named twice")
    for url in (account.starpulse_url for account in accounts):
        if url and urlsplit(url).scheme not in {"http", "https"}:
            raise ValueError(f"starpulse_url {url!r} needs http:// or https://")
    return accounts


def table(account: AccountFile, env: Mapping[str, str]) -> str:
    """`account`'s `[[accounts]]` table, its sessions taking `env`."""
    # a JSON string or number is a TOML one
    # not escaped to ASCII: TOML refuses the surrogate pair JSON would spell an emoji with
    said = account.model_dump(exclude_unset=True, exclude={"env"})
    lines = [f"{name} = {json.dumps(value, ensure_ascii=False)}" for name, value in said.items()]
    if env:
        lines.append(f"env = {{ {', '.join(f'{name} = {json.dumps(value)}' for name, value in env.items())} }}")
    return "\n".join(["[[accounts]]", *lines, ""])


def differences(held: Mapping[str, Any], accounts: Sequence[AccountFile]) -> list[str]:
    """Each answer of `accounts` that the settings `held` do not hold, one sentence each."""
    rows = {(row.get("harness"), row.get("name")): row for row in held.get("accounts", [])}
    found = []
    for account in accounts:
        if (row := rows.get((account.harness, account.name))) is None:
            found.append(f"lists no {account.harness} account {account.name!r}")
            continue
        found += [
            f"holds another {name} for account {account.name!r}"
            for name, value in account.model_dump(exclude_unset=True).items()
            if row.get(name) != value
        ]
    return found
