"""The kinds of adapter an install can configure: how each one's settings are read."""

import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from typing import Any, cast

import _starpulse_intake

from starpulse.contracts.github_config import GitHub, github_of
from starpulse.harness.model.claude_code_config import ClaudeCode, ClaudeCodeError, check_patterns, claude_code_of

__all__ = ["CATALOG", "Kind", "parse_claude_code", "parse_github"]

logger = logging.getLogger(__name__)


def _judged(adapter: str, raw: Any) -> None:
    """Raise a `ValueError` naming the key to fix when the kind `adapter` cannot run `raw` (`starpulse-intake`)."""
    if fault := _starpulse_intake.settings_fault(adapter, json.dumps(raw)):
        raise ValueError(fault)


def parse_github(raw: object) -> GitHub:
    """The `github` settings of an enabled row; the caller passes none for a config without one."""
    _judged("github", raw)
    return github_of(raw)


def parse_claude_code(raw: object) -> ClaudeCode | None:
    """The `claude_code` settings, or `None` for none."""
    if raw is None:
        return None
    _judged("claude_code", raw)
    settings = cast("dict[str, object]", raw)  # the rules accept an object alone
    check_patterns(settings)
    if "port" in settings:
        logger.warning("claude_code: port is deprecated and ignored; release 0.7.0 removes it")
    return claude_code_of(raw)


def _any(raw: Any) -> str:
    """The writer judges everything such settings hold."""
    return ""


def _patterns(raw: Any) -> str:
    """What Python's `re`, which reads them, finds wrong with the patterns `raw` holds; empty when nothing."""
    try:
        check_patterns(raw)
    except ClaudeCodeError as exc:
        return str(exc)
    return ""


@dataclass(frozen=True)
class Kind:
    parse: Callable[[Any], Any]
    """The typed settings of a row's `settings`; raises a `ValueError` naming the key to fix."""
    readable: Callable[[Any], str] = _any
    """What only Python can judge of them, told to the writer."""


#: The adapters `serve` knows how to configure, by the name their `adapter_config` row carries. Enabling one stores its
#: row, which `config.load` hands to the listener or receiver that runs it at the next start.
CATALOG: dict[str, Kind] = {
    "github": Kind(parse_github),
    "claude_code": Kind(parse_claude_code, readable=_patterns),
    "job": Kind(partial(_judged, "job")),
    "deploy": Kind(partial(_judged, "deploy")),
}
