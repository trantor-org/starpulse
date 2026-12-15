"""A `follow` that delivers scripted entries, for a test of a consumer that needs no NATS server."""

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path
from typing import Any

from starpulse.runtime.follow import Entry, Handler, Outcome


def _matches(pattern: str, subject: str) -> bool:
    wanted, found = pattern.split("."), subject.split(".")
    if wanted[-1] == ">":
        return len(found) > len(wanted) - 1 and all(w in ("*", f) for w, f in zip(wanted[:-1], found, strict=False))
    return len(wanted) == len(found) and all(w in ("*", f) for w, f in zip(wanted, found, strict=True))


class ScriptedFollow:
    """Stands in for `follow`: each call runs `started`, hands its handler the scripted entries its subject matches, in
    batches of at most `batch`, records each outcome in `outcomes` as `(durable, event ids, outcome)`, its arguments in
    `calls` and returns.
    A raised exception is recorded as `RETRY`, as the real call settles it."""

    def __init__(self, entries: Sequence[Entry]) -> None:
        self.entries = list(entries)
        self.outcomes: list[tuple[str, list[str], Outcome]] = []
        self.running = asyncio.Lock()  # one follow delivers at a time, so a consumer's handlers never overlap in a test
        self.calls: list[tuple[str, str, dict[str, Any]]] = []  # `(subject, durable, options)` of each follow

    async def __call__(
        self,
        config: Path,
        subject: str,
        durable: str,
        handler: Handler,
        stop: asyncio.Event,
        *,
        batch: int = 1,
        started: Callable[[], Awaitable[object]] | None = None,
        **options: Any,
    ) -> None:
        self.calls.append((subject, durable, {"batch": batch, **options}))
        if started:
            await started()
        async with self.running:
            held = [entry for entry in self.entries if _matches(subject, entry.subject)]
            for at in range(0, len(held), batch):
                group = held[at : at + batch]
                try:
                    outcome = await handler(group)
                except Exception:
                    outcome = Outcome.RETRY
                self.outcomes.append((durable, [entry.event_id for entry in group], outcome))
