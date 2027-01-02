"""The key-value buckets of the NATS server `serve` supervises, as the workers and the page open them."""

from functools import cache
from typing import Any

from starpulse.bridge.publishing.bucket import JetStreamBucket, purge
from starpulse.event_log.state.bucket import (
    GITHUB,
    GITHUB_READS,
    LEDGERS,
    LEDGERS_TTL_S,
    STATE,
    Bucket,
)


def url(config: Any) -> str:
    return f"nats://127.0.0.1:{config.bridge.port}"


def state(config: Any) -> Bucket:
    """The `state` bucket, one connection for every caller in this process."""
    return _state(url(config))


@cache
def _state(at: str) -> Bucket:
    return JetStreamBucket(at, STATE)


def ledgers(config: Any) -> Bucket:
    return JetStreamBucket(url(config), LEDGERS, ttl=LEDGERS_TTL_S)


def purge_old_copies(config: Any) -> None:
    """Remove the `state` entries an earlier release held finished tasks' spend in; the database holds it."""
    purge(url(config), STATE, ("signal_folds.spend_peer", "slice_metrics.settled"))


def github(config: Any) -> Bucket:
    return JetStreamBucket(url(config), GITHUB)


def github_reads(config: Any) -> Bucket:
    return JetStreamBucket(url(config), GITHUB_READS)
