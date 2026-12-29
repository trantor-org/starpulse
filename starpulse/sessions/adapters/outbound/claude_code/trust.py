"""Claude Code's settings of an account: who is signed in."""

import json
from collections.abc import Mapping
from pathlib import Path


def account_uuid(env: Mapping[str, str]) -> str:
    """The uuid of the account signed in where `env` selects; empty when its settings name none."""
    settings = Path(env.get("CLAUDE_CONFIG_DIR") or env.get("HOME") or Path.home()) / ".claude.json"
    try:
        return str(json.loads(settings.read_text())["oauthAccount"]["accountUuid"] or "")
    except OSError, ValueError, KeyError, TypeError:
        return ""
