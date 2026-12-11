"""The key-value buckets of the NATS server `serve` supervises, as the workers and the page open them."""

from typing import Any

from starpulse.bridge.bucket import JetStreamBucket
from starpulse.event_log.bucket import GITHUB, GITHUB_READS, LEDGERS, LEDGERS_TTL_S, SAVED, SAVED_TTL_S, STATE, Bucket


def url(config: Any) -> str:
    return f"nats://127.0.0.1:{config.bridge.port}"


def state(config: Any) -> Bucket:
    return JetStreamBucket(url(config), STATE)


def saved(config: Any) -> Bucket:
    return JetStreamBucket(url(config), SAVED, ttl=SAVED_TTL_S)


def ledgers(config: Any) -> Bucket:
    return JetStreamBucket(url(config), LEDGERS, ttl=LEDGERS_TTL_S)


def github(config: Any) -> Bucket:
    return JetStreamBucket(url(config), GITHUB)


def github_reads(config: Any) -> Bucket:
    return JetStreamBucket(url(config), GITHUB_READS)


def both(config: Any) -> tuple[Bucket, Bucket]:
    return state(config), saved(config)
