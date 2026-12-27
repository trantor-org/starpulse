"""A pull request's URL, turned to and from its repository and number by the forge adapter a composition root hands in."""

import re
from typing import TYPE_CHECKING, NamedTuple, Protocol

if TYPE_CHECKING:
    from starpulse.contracts.events.adapter_records import ChangeRef

__all__ = ["NO_FORGE", "Changes", "PullAt", "cited_pull", "link_url", "pull_at", "pull_url"]

#: `owner/name#7` or `owner/name/pull/7`, the short spellings that name no host.
_SHORT = re.compile(r"([^/\s#]+)/([^/\s#]+)(?:#|/pull/)(\d+)/?")


class Changes(Protocol):
    """What a forge answers about a URL: the one place a URL turns into a change reference and back."""

    @property
    def instance(self) -> str:
        """The configured adapter instance its references name."""
        ...

    def change_ref(self, url: str) -> ChangeRef:
        """The change `url` names; raises `ValueError` for a URL this forge does not own."""
        ...

    def change_url(self, ref: ChangeRef) -> str:
        """The URL of the change `ref` names; raises `ValueError` for an id this forge does not own."""
        ...


class _NoForge:
    """The translation of a composition that hands in no forge: no URL names a pull request."""

    instance = ""

    def change_ref(self, url: str) -> ChangeRef:
        raise ValueError(f"{url!r} is not read: no forge is configured")

    def change_url(self, ref: ChangeRef) -> str:
        raise ValueError(f"{ref.id!r} has no URL: no forge is configured")


NO_FORGE: Changes = _NoForge()


class PullAt(NamedTuple):
    owner: str
    name: str
    number: int

    @property
    def repo(self) -> str:
        return f"{self.owner}/{self.name}"


def pull_at(changes: Changes, url: str) -> PullAt | None:
    """The pull request the page URL `url` names on the forge, None for any other text."""
    try:
        ref = changes.change_ref(url)
    except ValueError:
        return None
    repo, _, number = ref.id.rpartition(":")
    owner, _, name = repo.partition("/")
    return PullAt(owner, name, int(number))


def cited_pull(changes: Changes, text: str) -> PullAt | None:
    """The pull request `text` cites as `owner/name#N` or its page URL."""
    if found := _SHORT.fullmatch(text):
        return PullAt(found[1], found[2], int(found[3]))
    return pull_at(changes, text)


def pull_url(changes: Changes, repo: str, number: int | str) -> str:
    """The page of the pull request `number` of `repo` (`owner/name`)."""
    from starpulse.contracts.events.adapter_records import ChangeRef  # noqa: PLC0415 -- loading a native board loads no pydantic

    return changes.change_url(ChangeRef(adapter=changes.instance, id=f"{repo}:{number}"))


def link_url(changes: Changes, ref: str) -> str | None:
    """A stored link's reference (`change:<instance>:owner/name:7`) as the page of its pull request; None for one the
    forge does not own."""
    kind, _, rest = ref.partition(":")
    instance, _, identity = rest.partition(":")
    if kind != "change":
        return None
    from starpulse.contracts.events.adapter_records import ChangeRef  # noqa: PLC0415 -- same

    try:
        return changes.change_url(ChangeRef(adapter=instance, id=identity))
    except ValueError:
        return None
