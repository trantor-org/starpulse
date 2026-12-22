"""Harness adapters: Claude Code and the OTLP receiver, and the harness tiers."""

import importlib
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from starpulse.harness.adapters.inbound.otlp import (
        ASSISTANT_RESPONSE,
        BRANCH,
        SKILL_ACTIVATED,
        TOOL_RESULT,
        USER_PROMPT,
        LogEvent,
        parse,
        receiver,
    )
    from starpulse.harness.model.activity import paths
    from starpulse.harness.model.harnesses import (
        Harness,
        HarnessError,
        Harnesses,
        Tier,
        load_harnesses,
        parse_harnesses,
    )

#: Each name and the module that defines it. They load on first use, so importing one submodule of the context does not
#: load the schema validator, the state-machine library or the database stack the others need.
_EXPORTS = {
    "Harness": ("starpulse.harness.model.harnesses", "Harness"),
    "HarnessError": ("starpulse.harness.model.harnesses", "HarnessError"),
    "Harnesses": ("starpulse.harness.model.harnesses", "Harnesses"),
    "Tier": ("starpulse.harness.model.harnesses", "Tier"),
    "load_harnesses": ("starpulse.harness.model.harnesses", "load_harnesses"),
    "parse_harnesses": ("starpulse.harness.model.harnesses", "parse_harnesses"),
    "ASSISTANT_RESPONSE": ("starpulse.harness.adapters.inbound.otlp", "ASSISTANT_RESPONSE"),
    "BRANCH": ("starpulse.harness.adapters.inbound.otlp", "BRANCH"),
    "SKILL_ACTIVATED": ("starpulse.harness.adapters.inbound.otlp", "SKILL_ACTIVATED"),
    "TOOL_RESULT": ("starpulse.harness.adapters.inbound.otlp", "TOOL_RESULT"),
    "USER_PROMPT": ("starpulse.harness.adapters.inbound.otlp", "USER_PROMPT"),
    "LogEvent": ("starpulse.harness.adapters.inbound.otlp", "LogEvent"),
    "parse": ("starpulse.harness.adapters.inbound.otlp", "parse"),
    "paths": ("starpulse.harness.model.activity", "paths"),
    "receiver": ("starpulse.harness.adapters.inbound.otlp", "receiver"),
}

__all__ = [
    "ASSISTANT_RESPONSE",
    "BRANCH",
    "SKILL_ACTIVATED",
    "TOOL_RESULT",
    "USER_PROMPT",
    "Harness",
    "HarnessError",
    "Harnesses",
    "LogEvent",
    "Tier",
    "load_harnesses",
    "parse",
    "parse_harnesses",
    "paths",
    "receiver",
]


def __getattr__(name: str) -> object:
    if name not in _EXPORTS:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module, attr = _EXPORTS[name]
    return getattr(importlib.import_module(module), attr)
