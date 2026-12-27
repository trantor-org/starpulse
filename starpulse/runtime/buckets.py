"""The key-value buckets of the NATS server `serve` supervises, as the workers and the page open them."""

from functools import cache
from typing import Any

from starpulse.bridge.publishing.bucket import JetStreamBucket
from starpulse.event_log.bucket import (
    GITHUB,
    GITHUB_READS,
    LATEST,
    LATEST_TTL_S,
    LEDGERS,
    LEDGERS_TTL_S,
    SAVED,
    SAVED_TTL_S,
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


def saved(config: Any) -> Bucket:
    return JetStreamBucket(url(config), SAVED, ttl=SAVED_TTL_S)


def ledgers(config: Any) -> Bucket:
    return JetStreamBucket(url(config), LEDGERS, ttl=LEDGERS_TTL_S)


def latest(config: Any) -> Bucket:
    """The `latest` bucket, one connection for every caller in this process."""
    return _latest(url(config))


@cache
def _latest(at: str) -> Bucket:
    return JetStreamBucket(at, LATEST, ttl=LATEST_TTL_S)


def github(config: Any) -> Bucket:
    return JetStreamBucket(url(config), GITHUB)


def github_reads(config: Any) -> Bucket:
    return JetStreamBucket(url(config), GITHUB_READS)


def both(config: Any) -> tuple[Bucket, Bucket]:
    return state(config), saved(config)
