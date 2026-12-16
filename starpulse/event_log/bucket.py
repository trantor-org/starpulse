"""The buckets the workers keep their state in, and the port they keep it through (`contracts.bucket`)."""

from starpulse.contracts.bucket import Bucket, Changes

__all__ = [
    "GITHUB",
    "GITHUB_READS",
    "LATEST",
    "LATEST_TTL_S",
    "LEDGERS",
    "LEDGERS_TTL_S",
    "SAVED",
    "SAVED_TTL_S",
    "STATE",
    "Bucket",
    "Changes",
]

#: The bucket holding the state workers keep: `pulls.<task>`, `pulls.answers` and `errors.<instance>`, and the scheduler's,
#: the task actor's and every other worker's state (`kept`), none of it under `pulls.` or `errors.`.
STATE = "state"
#: The bucket holding the `repo.number` key of each pull request save; a key expires after `SAVED_TTL_S`.
SAVED = "saved"
SAVED_TTL_S = 3600.0
#: The bucket holding each session's ledger under `harness.session`; a key expires `LEDGERS_TTL_S` after its last put, so a
#: session resumed within that time finds the ledger it ended with.
LEDGERS = "ledgers"
LEDGERS_TTL_S = 30 * 24 * 3600.0

#: The bucket holding each latest-value machine row (`event_log.latest`) under `<machine>.<task>`: the harness session's, rewritten on
#: each of its events. A key expires `LATEST_TTL_S` after its last put, as the retention prune drops a finished task's rows.
LATEST = "latest"
LATEST_TTL_S = 30 * 24 * 3600.0

#: The bucket holding the GitHub adapter's cursors: `redelivery`, the start of the last finished redelivery pass.
GITHUB = "github"
#: The bucket holding the GitHub reads' cursors and ETags, and each base's required contexts, as JSON under the name's key.
GITHUB_READS = "github-reads"
