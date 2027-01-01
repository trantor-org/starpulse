"""Claude Code's settings of an account: who is signed in."""

import json


def account_uuid(settings: bytes) -> str:
    """The uuid of the account signed in by `settings`, a `.claude.json`; empty when it names none."""
    try:
        return str(json.loads(settings)["oauthAccount"]["accountUuid"] or "")
    except ValueError, KeyError, TypeError:
        return ""
