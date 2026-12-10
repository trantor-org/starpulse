"""The kinds of adapter an install can configure: how each one's settings are read, and how its running adapter is built."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from starpulse.github.model.github_config import parse_github
from starpulse.harness_telemetry.model.claude_code_config import parse_claude_code
from starpulse.intake.port import Adapter

__all__ = ["CATALOG", "Kind"]


@dataclass(frozen=True)
class Kind:
    parse: Callable[[Any], Any]
    """The typed settings of a row's `settings`; raises a `ValueError` naming the key to fix."""
    build: Callable[[Any], Adapter] | None = None
    """The adapter on the port that `parse`'s settings configure; none while the adapter is not on the port yet, so
    enabling it stores the row and opens no route."""


#: The adapters `serve` knows how to configure, by the name their `adapter_config` row carries. Neither has an adapter on
#: the intake port yet, so enabling one stores its row, which `config.load` hands to the listener or receiver that runs
#: it today; a kind gains `build` when its adapter moves onto the port.
CATALOG: dict[str, Kind] = {"github": Kind(parse_github), "claude_code": Kind(parse_claude_code)}
