"""The `github` adapter's settings: the receiver `starpulse serve` runs at `/ingest/github`, and what it accepts.

They are the `settings` of its `adapter_config` row (`PUT /api/admin/adapters/github`). With the row enabled, the
`pulls` child listens for GitHub App webhook deliveries on `host:port`, verifies each signed one and publishes it to the
`intake` stream before it answers; without one no receiver runs.

- `secret_env`: the name of the environment variable that holds the App's webhook secret (required; the secret itself
  never goes in the config).
- `organisation`, `repositories`: whose deliveries are saved, an owner and `owner/name` entries; at least one is required.
- `max_body_bytes`: the largest body accepted (default 5 MiB).
- `host`, `port`: where to bind (default `127.0.0.1:8767`; a container that publishes the port needs a wider host).
- `reconcile_token_env`: the name of the environment variable that holds a GitHub token able to read the App's deliveries
  and redeliver them. With it, the listener asks GitHub to redeliver each failed delivery when it starts; without it,
  it does not.
- `external_consumers`: names of durable consumers of the `intake.github.>` subjects that another process pulls (default
  none). StarPulse creates each, reading every event the adapter accepts, and never runs it, so the stream keeps a delivery
  until that process acked it.
- `head_checks`: checks required of a pull request by its head branch, beside what its base's rules require (default
  none). Each is `{repository, branch, check}`: an `owner/name`, a glob of the head branch and the check's name. Until
  the check passes, the head's rollup is not `passed`.
"""

import re
from dataclasses import dataclass
from fnmatch import fnmatchcase

__all__ = ["GitHub", "GitHubConfigError", "HeadCheck", "parse_github"]

_ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_CONSUMER = re.compile(r"[a-z][a-z0-9-]*")
#: `inbox_files` was the old inbox databases `migrate` copied; a stored row may still name it, and it is read for nothing.
_KEYS = {
    "secret_env",
    "inbox_files",
    "organisation",
    "repositories",
    "max_body_bytes",
    "host",
    "port",
    "reconcile_token_env",
    "external_consumers",
    "head_checks",
}
_HEAD_CHECK_KEYS = {"repository", "branch", "check"}


class GitHubConfigError(ValueError):
    """The table cannot be read; the message names the key to fix."""


@dataclass(frozen=True)
class HeadCheck:
    repository: str
    branch: str
    check: str


@dataclass(frozen=True)
class GitHub:
    secret_env: str
    organisation: str | None = None
    repositories: tuple[str, ...] = ()
    max_body_bytes: int = 5 * 1024 * 1024
    host: str = "127.0.0.1"
    port: int = 8767
    reconcile_token_env: str | None = None
    external_consumers: tuple[str, ...] = ()
    head_checks: tuple[HeadCheck, ...] = ()

    def required_of_head(self, repository: str, head_ref: str) -> frozenset[str]:
        """The `head_checks` of `repository` whose glob matches the branch `head_ref`."""
        return frozenset(
            head.check
            for head in self.head_checks
            if head.repository == repository and fnmatchcase(head_ref, head.branch)
        )

    def accepts(self, repository: str) -> bool:
        """Whether `repository` (`owner/name`) belongs to the organisation or is listed."""
        owner = repository.partition("/")[0]
        return repository in self.repositories or (self.organisation is not None and owner == self.organisation)


def _text(raw: dict[str, object], key: str) -> str | None:
    value = raw.get(key)
    if value is not None and (not isinstance(value, str) or not value):
        raise GitHubConfigError(f"github: {key} must be a non-empty string")
    return value


def _env(raw: dict[str, object], key: str) -> str | None:
    """`key`'s environment-variable name: a setting holds the name, so a value that cannot be one is refused unread."""
    value = _text(raw, key)
    if value is not None and not _ENV_NAME.fullmatch(value):
        raise GitHubConfigError(f"github: {key} must be the name of an environment variable, not its value")
    return value


def _whole(raw: dict[str, object], key: str, default: int, upper: int | None = None) -> int:
    value = raw.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int) or value < 1 or (upper is not None and value > upper):
        bound = f"1 to {upper}" if upper else "1 or more"
        raise GitHubConfigError(f"github: {key} must be a whole number from {bound}")
    return value


def _head_checks(raw: dict[str, object]) -> tuple[HeadCheck, ...]:
    listed = raw.get("head_checks", [])
    if not isinstance(listed, list) or not all(
        isinstance(entry, dict)
        and entry.keys() == _HEAD_CHECK_KEYS
        and all(isinstance(value, str) and value for value in entry.values())
        for entry in listed
    ):
        raise GitHubConfigError("github: head_checks must be a list of {repository, branch, check} strings")
    return tuple(HeadCheck(**entry) for entry in listed)


def parse_github(raw: object) -> GitHub:
    """The `github` settings of an enabled row; the caller passes none for a config without one. Each refusal names the key to fix."""
    if not isinstance(raw, dict):
        raise GitHubConfigError("github settings must be an object")
    if unknown := sorted(raw.keys() - _KEYS):
        raise GitHubConfigError(f"github: unknown key(s) {', '.join(unknown)}; known: {', '.join(sorted(_KEYS))}")
    secret_env = _env(raw, "secret_env")
    if secret_env is None:
        raise GitHubConfigError("github: secret_env names the environment variable that holds the webhook secret")
    organisation = _text(raw, "organisation")
    listed = raw.get("repositories", [])
    if not isinstance(listed, list) or not all(
        isinstance(r, str) and r.count("/") == 1 and all(r.split("/")) for r in listed
    ):
        raise GitHubConfigError("github: repositories must be a list of owner/name strings")
    if organisation is None and not listed:
        raise GitHubConfigError("github: name an organisation or repositories to accept")
    external = raw.get("external_consumers", [])
    if not isinstance(external, list) or not all(isinstance(n, str) and _CONSUMER.fullmatch(n) for n in external):
        raise GitHubConfigError(
            "github: external_consumers must be a list of consumer names (lowercase letters, digits, -)"
        )
    defaults = GitHub(secret_env)
    return GitHub(
        secret_env=secret_env,
        organisation=organisation,
        repositories=tuple(listed),
        max_body_bytes=_whole(raw, "max_body_bytes", defaults.max_body_bytes),
        host=_text(raw, "host") or defaults.host,
        port=_whole(raw, "port", defaults.port, 65535),
        reconcile_token_env=_env(raw, "reconcile_token_env"),
        external_consumers=tuple(external),
        head_checks=_head_checks(raw),
    )
