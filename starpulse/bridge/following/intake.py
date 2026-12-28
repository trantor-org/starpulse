"""The `intake` JetStream stream every external adapter publishes to, on subjects `intake.<adapter>.<event type>`.

The stream is the shared durable-consumer core's (`bridge.following.durable`): interest retention, so a message stays only until
every consumer filtering its subject acked it, and no size cap. An adapter is `enable`d with its durable consumers, which
exist before its subjects accept a message; `retire` stops accepting first and deletes the consumers last, since a
message published to a subject no consumer filters is dropped. A refused publish raises `Unavailable`, which the
receiver answers as a 503. The consumers listed for `/metrics` are the server's, so any instance reads them all.
"""

import logging
import os
import re
import sys
from collections.abc import Mapping, Sequence

from starpulse.bridge.following.consumers import all_consumers
from starpulse.bridge.following.durable import JetStreamStream, consumer_config
from starpulse.event_log.outbox.stream import Unavailable

STREAM = "intake"
SUBJECTS = "intake.>"

logger = logging.getLogger(__name__)


def subject(adapter: str, event_type: str) -> str:
    return f"intake.{adapter}.{event_type}"


class Intake(JetStreamStream):
    def __init__(self, url: str) -> None:
        super().__init__(url, STREAM, [SUBJECTS])
        self._open: dict[str, list[str]] = {}

    def enable(self, adapter: str, consumers: Mapping[str, Sequence[str]]) -> None:
        """Create the durable `<adapter>-<name>` consumer of each `name: event types`, then accept the adapter's messages."""
        if not re.fullmatch(r"[\w-]+", adapter):
            raise ValueError(f"intake: {adapter!r} cannot be a subject token")
        configs = [
            consumer_config(f"{adapter}-{name}", [subject(adapter, t) for t in types])
            for name, types in consumers.items()
        ]
        self.add(configs)
        self._open[adapter] = [str(config.durable_name) for config in configs]

    def accept(self, adapter: str) -> None:
        """Accept `adapter`'s messages for consumers another process created, creating none; raises `Unavailable` while no
        consumer filters its subjects, since the stream would drop what is published."""
        if not (held := self._link.run(lambda js: _filtering(js, subject(adapter, "")))):
            raise Unavailable(f"intake: {adapter} has no consumers yet")
        self._open[adapter] = held

    def retire(self, adapter: str) -> None:
        """Stop accepting `adapter`'s messages, then delete each consumer filtering its subjects, whichever start created it."""
        self._open.pop(adapter, None)
        prefix = subject(adapter, "")
        held = self._link.run(lambda js: _filtering(js, prefix))
        if held:  # a message published while its consumers are gone is dropped, so a deletion names who made it
            logger.warning(
                "intake: pid %d (%s) retires %s, deleting %s",
                os.getpid(),
                " ".join(sys.argv),
                adapter,
                ", ".join(sorted(held)),
            )
        self.remove(held)

    def publish(self, subject: str, body: bytes, msg_id: str) -> bool:
        parts = subject.split(".")
        if len(parts) < 3 or parts[1] not in self._open:
            raise Unavailable(f"intake: {subject} has no consumers")
        return super().publish(subject, body, msg_id)

    def consumers(self) -> list[str]:
        return self._link.run(lambda js: _names(js))


async def _names(js) -> list[str]:  # noqa: ANN001
    return [str(info.name) for info in await all_consumers(js, STREAM)]


async def _filtering(js, prefix: str) -> list[str]:  # noqa: ANN001
    return [
        str(info.name)
        for info in await all_consumers(js, STREAM)
        if any(f.startswith(prefix) for f in info.config.filter_subjects or [info.config.filter_subject or ""])
    ]
