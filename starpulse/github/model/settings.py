"""The `github` adapter's settings: the receiver `starpulse serve` runs at `/ingest/github`, and what it accepts.

They are the `settings` of its `adapter_config` row (`PATCH /api/v1/admin/adapters/github`). With the row enabled, the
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
  the check passes, the head's verdict is not `passed`.
- `clones`: `owner/name` to the absolute path of a local clone whose `origin` is that repository (default none). A push
  to a base of such a repository judges its open pull requests' conflicts with `git` there instead of asking GitHub,
  and the task actor reads their heads from `origin` there.
- `summary_checks`: checks that only sum up other checks (default none). Each is `{repository, check}`. A listed check's
  failure sends no second message once another required check on the commit has failed; it still reads as failing.
"""

from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from typing import Any, cast

from starpulse.intake.declaration.catalog import CATALOG
from starpulse.intake.receiving.routes import DEFAULT_PORT

__all__ = ["GitHub", "HeadCheck", "SummaryCheck", "parse_github"]


@dataclass(frozen=True)
class HeadCheck:
    repository: str
    branch: str
    check: str


@dataclass(frozen=True)
class SummaryCheck:
    repository: str
    check: str


@dataclass(frozen=True)
class GitHub:
    secret_env: str
    organisation: str | None = None
    repositories: tuple[str, ...] = ()
    max_body_bytes: int = 5 * 1024 * 1024
    host: str = "127.0.0.1"
    port: int = DEFAULT_PORT
    reconcile_token_env: str | None = None
    external_consumers: tuple[str, ...] = ()
    head_checks: tuple[HeadCheck, ...] = ()
    clones: dict[str, str] = field(default_factory=dict)
    summary_checks: tuple[SummaryCheck, ...] = ()

    def summaries_of(self, repository: str) -> frozenset[str]:
        """The `summary_checks` of `repository`."""
        return frozenset(summary.check for summary in self.summary_checks if summary.repository == repository)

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


def parse_github(raw: object) -> GitHub:
    """The `github` settings of an enabled row, judged by the intake rules; the caller passes none for a config without one."""
    CATALOG["github"].parse(raw)
    row = cast(dict[str, Any], raw)
    return GitHub(
        secret_env=row["secret_env"],
        organisation=row.get("organisation"),
        repositories=tuple(row.get("repositories", ())),
        max_body_bytes=row.get("max_body_bytes", GitHub.max_body_bytes),
        host=row.get("host") or GitHub.host,
        port=row.get("port", GitHub.port),
        reconcile_token_env=row.get("reconcile_token_env"),
        external_consumers=tuple(row.get("external_consumers", ())),
        head_checks=tuple(HeadCheck(**entry) for entry in row.get("head_checks", ())),
        clones=dict(row.get("clones", {})),
        summary_checks=tuple(SummaryCheck(**entry) for entry in row.get("summary_checks", ())),
    )
