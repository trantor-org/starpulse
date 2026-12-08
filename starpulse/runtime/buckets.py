"""The key-value buckets of the NATS server `serve` supervises, as the workers and the page open them."""

from typing import Any

from starpulse.bridge.bucket import JetStreamBucket
from starpulse.event_log.bucket import SAVED, SAVED_TTL_S, STATE, Bucket


def _url(config: Any) -> str:
    return f"nats://127.0.0.1:{config.bridge.port}"


def state(config: Any) -> Bucket:
    return JetStreamBucket(_url(config), STATE)


def saved(config: Any) -> Bucket:
    return JetStreamBucket(_url(config), SAVED, ttl=SAVED_TTL_S)


def both(config: Any) -> tuple[Bucket, Bucket]:
    return state(config), saved(config)
