"""The key-value buckets of the NATS server `serve` supervises, as the workers and the page open them; with `[bridge] enabled = false` there is no server, and each bucket is `Absent`."""

from typing import Any

from starpulse.bridge.bucket import JetStreamBucket
from starpulse.event_log.bucket import SAVED, SAVED_TTL_S, STATE, Absent, Bucket


def _url(config: Any) -> str:
    return f"nats://127.0.0.1:{config.bridge.port}"


def state(config: Any) -> Bucket:
    return JetStreamBucket(_url(config), STATE) if config.bridge.enabled else Absent()


def saved(config: Any) -> Bucket:
    return JetStreamBucket(_url(config), SAVED, ttl=SAVED_TTL_S) if config.bridge.enabled else Absent()


def both(config: Any) -> tuple[Bucket, Bucket]:
    return state(config), saved(config)
