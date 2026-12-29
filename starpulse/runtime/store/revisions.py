"""`starpulse revisions`: print the migration chain this release ships, so a deploy can tell which stores it opens.

It prints one JSON line: `head` (the chain's one head, null for an empty or forked chain), `revisions`, each
revision the release opens a store at, mapped to the revisions it revises, and `marked`, those that rename or drop, which
a rollback downgrades. It reads no store and no config.
"""

import json
from collections.abc import Sequence

lazy from starpulse.event_log.database.migrate import chain, marked

__all__ = ["main"]


def main(argv: Sequence[str] | None = None) -> int:
    head, revisions = chain()
    print(json.dumps({"head": head, "revisions": revisions, "marked": sorted(marked())}))
    return 0
