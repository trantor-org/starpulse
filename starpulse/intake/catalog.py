"""The kinds of adapter an install can configure: how each one's settings are read."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from starpulse.github.model.github_config import parse_github
from starpulse.harness.model.claude_code_config import parse_claude_code

__all__ = ["CATALOG", "Kind"]


def _no_settings(raw: Any) -> None:
    """The `job` and `deploy` adapters take no settings: they ride the receiver the other adapters open."""
    if raw:
        raise ValueError(f"unknown key(s) {', '.join(sorted(raw))}; this adapter takes no settings")


@dataclass(frozen=True)
class Kind:
    parse: Callable[[Any], Any]
    """The typed settings of a row's `settings`; raises a `ValueError` naming the key to fix."""


#: The adapters `serve` knows how to configure, by the name their `adapter_config` row carries. Enabling one stores its
#: row, which `config.load` hands to the listener or receiver that runs it at the next start.
CATALOG: dict[str, Kind] = {
    "github": Kind(parse_github),
    "claude_code": Kind(parse_claude_code),
    "job": Kind(_no_settings),
    "deploy": Kind(_no_settings),
}
