"""The `github-listen` child of `serve`: it verifies each signed GitHub delivery and holds it in the `intake` stream
before it answers, so `starpulse reload`, a migrate hold included, leaves GitHub answered.

It reads the store only for its config as it starts, so `Supervisor.hold` leaves it and the NATS server running, and a
reload keeps the running child while `runs_on` is unchanged. The `pulls` child creates the stream's consumers and reads
what the child holds once it runs again.
"""

import argparse
import dataclasses
import hashlib
import json
import logging
import os
from collections.abc import Sequence
from importlib.metadata import version
from pathlib import Path
from typing import Any

from starpulse.runtime.serving.listen import handed_socket
from starpulse.runtime.supervising import launch
from starpulse.runtime.supervising.hold import GITHUB_LISTEN_FD_ENV, hold, watch_supervisor
lazy from starpulse.bridge.following.intake import Intake
lazy from starpulse.event_log.metrics import series
lazy from starpulse.event_log.outbox.stream import Unavailable
lazy from starpulse.event_log.wakes.wake import StopEvent
lazy from starpulse.github.adapters.inbound.github_route import GitHubRoute
lazy from starpulse.github.adapters.inbound.redeliver import RedeliverOnArrival, app_client
lazy from starpulse.intake.receiving.receiver import Limits, Receiver, bind
lazy from starpulse.runtime.collaborators import buckets, wiring

CHILD = "github-listen"
#: The files under the package whose change replaces a running child: what a delivery passes through.
_SOURCES = (
    "bridge/following/consumers.py",
    "bridge/following/durable.py",
    "bridge/following/intake.py",
    "bridge/publishing/publisher.py",
    "event_log/metrics/series.py",
    "event_log/metrics/sieve.py",
    "github/adapters/inbound/github_route.py",
    "github/adapters/inbound/redeliver.py",
    "github/adapters/outbound/app_jwt.py",
    "github/adapters/outbound/rest.py",
    "github/model/delivery.py",
    "github/model/keeps.py",
    "github/model/reconcile.py",
    "github/model/settings.py",
    "intake/declaration/__init__.py",
    "intake/receiving/envelope.py",
    "intake/receiving/metrics.py",
    "intake/receiving/port.py",
    "intake/receiving/receiver.py",
    "runs/ports/github_rest.py",
    "runtime/github_listen/listener.py",
)
#: Seconds between tries while the NATS server or the address is not there.
_RETRY_S = 2.0

log = logging.getLogger(__name__)


def command(config: Path | None) -> list[str]:
    """The `github-listen` child `serve` supervises."""
    return [
        launch.interpreter(),
        "-m",
        "starpulse.runtime.github_listen",
        *(["--config", str(config)] if config else []),
    ]


def runs_on(child: Sequence[str], port: int, settings: Any, nats_port: int) -> str:
    """A digest of what the child `child` starts runs on: the sources a delivery passes through, the NATS and HTTP clients, its
    flags, its `port`, the `github` adapter's `settings` and the `nats_port` it publishes to. The interpreter is left out,
    as each release has its own."""
    read = json.dumps(
        [*(version(name) for name in ("nats-py", "httpx2")), port, nats_port, dataclasses.asdict(settings), *child[1:]],
        sort_keys=True,
        default=list,
    )
    package = Path(__file__).parents[2]
    return hashlib.sha256(read.encode() + b"".join((package / name).read_bytes() for name in _SOURCES)).hexdigest()


def _open(config: Any, intake: Intake, listening: Any) -> Receiver:
    """The receiver, accepting once the stream has the consumers that read a delivery."""
    settings, env = config.github, config.github.reconcile_token_env
    arrived = RedeliverOnArrival(app_client(env)) if env else None
    route = GitHubRoute(settings, os.environ[settings.secret_env].encode(), arrived)
    intake.accept(route.name)
    return bind(
        {route.name: route},
        intake,
        lambda: True,
        Limits(),
        host=settings.host,
        port=config.bridge.github_listen_port,
        listening=listening,
        exposition=lambda: series.exposition(skip=("intake",)),  # the receiver renders its intake series itself
    )


def main(argv: list[str] | None = None) -> None:
    logging.basicConfig(level=logging.INFO)
    parser = argparse.ArgumentParser(
        prog=CHILD, description="Hold GitHub's deliveries in the intake stream for `serve`."
    )
    parser.add_argument("--config", type=Path)
    args = parser.parse_args(argv)
    watch_supervisor()
    config = wiring.read_config(parser, args.config)
    listening = handed_socket(GITHUB_LISTEN_FD_ENV)
    stop, intake = StopEvent(), Intake(buckets.url(config))  # one link across the tries: each starts a thread
    while True:
        try:
            receiver = _open(
                config, intake, listening.dup() if listening else None
            )  # a failed try closes what it was given
        except (Unavailable, OSError) as exc:
            log.warning("the listener is not open yet (%s); trying again in %.0f s", exc, _RETRY_S)
            stop.wait(_RETRY_S)
        else:
            break
    hold(stop, lambda: None)
    receiver.stop()
