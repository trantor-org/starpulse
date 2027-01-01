"""The scheduler's runtime started over a board: the sampler and the dispatch loop, on daemon threads.

`starpulse worker scheduler` starts it as its own process (`starpulse.scheduler.bin.scheduler_worker`), a child `serve` supervises. It is not
imported at the top of `starpulse.runtime.serving.server`, so the Delivery worker's import closure holds no scheduler module.
"""

import threading
import time
from collections.abc import Callable, Mapping
from functools import partial
from typing import Any

from starpulse.board.model.board_feed import BoardFeed
from starpulse.event_log.asks import start_requests
from starpulse.event_log.log.event_log import EventLog
from starpulse.event_log.state.bucket import Bucket
from starpulse.event_log.wakes.wake import StopEvent
from starpulse.scheduler.adapters.pressure import watch
from starpulse.scheduler.adapters.runtime import Runtime
from starpulse.scheduler.adapters.runtime import build as build_scheduler
from starpulse.scheduler.bin.blocks import SchedulerConfig
from starpulse.sessions.ports.harness import NO_MACHINE, Reach, written_or_none


def _aside(end: Callable[[str, str], bool] | None) -> Callable[[str], None]:
    """The scheduler's end of a gone session, run off its loop: the end waits for the reap, which can take minutes."""
    if end is None:
        return lambda task: None
    return lambda task: threading.Thread(target=end, args=(task, ""), name="scheduler-end", daemon=True).start()


def start_scheduler(
    config: SchedulerConfig,
    feed: BoardFeed,
    log: EventLog,
    stop: StopEvent,
    probe: Callable[[], Mapping[Any, float]],
    publish: Callable[[str, dict[str, Any]], None] | None = None,
    *,
    state: Bucket,
    delivered: Callable[[EventLog, Mapping[str, Any]], bool],
    rooms: Callable[..., Callable[[], bool]] = lambda *_: lambda: True,
    ends: Callable[..., Callable[[str, str], bool] | None] = lambda *_: None,
    opens: Callable[..., Callable[[], str] | None] = lambda *_: None,
    reach: Callable[..., Reach] = lambda *_: NO_MACHINE,
    clock: Callable[[], float] = time.time,
) -> Runtime:
    """The scheduler's runtime with its sampler and dispatch loop running on daemon threads until `stop` is set.

    The loop admits from the lane `[scheduler] lane` names (else the board's initial lane) and hands each pick to the
    task actor, which starts the session once Sessions has room; the scheduler starts none itself.
    `runtime` passes `probe` (the host's CPU and memory use), `delivered`, `rooms` (the check that an account has room, which wakes the loop when room frees),
    `ends` (what ends a gone session), `opens` (the harness the next pick opens on) and `reach` (what finds a session's machine), as no context imports them.
    """

    def merged(agent: Mapping[str, Any]) -> bool:
        return delivered(log, agent)

    harness = config.session_harness()

    def eligible() -> str:
        initial = next(state["id"] for state in feed.machines["board"]["states"] if state.get("initial"))
        return config.scheduler.eligible_lane(initial, feed.roles)

    started: list[Runtime] = []

    def wake() -> None:
        if started and started[0].loop is not None:
            started[0].loop.wake()

    def hand_over(task: str, **_: object) -> str:
        """The pick as the one waiting start the task actor sends; no session address."""
        start_requests.pick(state, task, clock())
        return ""

    runtime = build_scheduler(
        config.scheduler,
        log,
        state,
        feed,
        probe,
        start=hand_over,
        merged=merged,
        lane=eligible(),
        clock=clock,
        transcript=partial(written_or_none, harness, reach=reach(config, log)),
        end=_aside(ends(config, log)),
        room=rooms(log, config.bridge.board, config.account_room_alert, wake, stop),
        opens=opens(config, log, state, feed),
    )
    started.append(runtime)
    runtime.wire_status(publish or feed.publish)
    pressure = threading.Event()
    watch(stop, pressure)
    threading.Thread(
        target=runtime.sampler.run_forever, args=(stop, pressure), name="scheduler-sampler", daemon=True
    ).start()
    if (loop := runtime.loop) is not None:
        feed.on_swapped(lambda: loop.admit_from(eligible()))
        threading.Thread(target=loop.run_forever, args=(stop,), name="scheduler-loop", daemon=True).start()
    return runtime
