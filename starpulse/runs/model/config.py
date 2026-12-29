"""The Runs context's config section: each `[[runs]]` instance and each sender adapter that posts CloudEvents."""

from collections.abc import Mapping
from dataclasses import dataclass, field

from starpulse.board.model.commit_keys import CommitKeys
from starpulse.ssh import SshRoute

#: The most events one CloudEvents batch may hold.
MAX_BATCH = 200
#: The largest CloudEvents batch accepted: `MAX_BATCH` events of a few hundred bytes each, with room for long keys.
MAX_BATCH_BODY = 1024 * 1024


@dataclass(frozen=True)
class RunsInstance:
    """One configured runs adapter: the workflows it lists are shown as `<name>/<workflow>`."""

    name: str
    type: str | None
    """The adapter module that reads the instance: a name under `starpulse`, or a dotted module path; none: a push-only instance."""
    url: str | None
    """What the adapter reads; none with no type."""
    domains: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    """The page's groups of this instance's workflows, in the order it lays them out; a nested domain lists its workflows name-sorted."""
    processes: Mapping[str, tuple[tuple[str, tuple[str, ...]], ...]] = field(default_factory=dict)
    """Each domain's ordered `(process, workflows)` packages; an empty tuple is a flat domain."""
    commit: CommitKeys | None = None
    """The `[runs.commit]` table; none: the instance declares no such parameters."""
    start_url: str | None = None
    """The runner's own start page; none: the instance's jobs have no Run in link."""
    ssh: SshRoute | None = None
    """The machine the adapter reads over SSH; none: it reads where it runs. Only the systemd adapter takes one."""


@dataclass(frozen=True)
class Producer:
    """An adapter a sender posts CloudEvents to; `token_env` names the variable holding its password, and the sender
    may write only the `machines` named here, as the actors each machine's `writers` allow."""

    name: str
    token_env: str
    machines: tuple[str, ...]
    adapter: str | None = None
    """A run Adapter type (`[[runs]]` `type`) whose own status labels this producer's Step events carry; the ingest reads
    each through that adapter's `status_of`, so a hook posts its system's label as it is."""
