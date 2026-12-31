"""The Claude Code adapter on its own, `python -m starpulse.runtime.claude_code`: the shared intake receiver with the
adapter's routes, and the fold of the exports they publish, for a server that runs no `claude_code` adapter."""

import argparse
import threading
from pathlib import Path

from starpulse.event_log.database.opening import open_event_log
from starpulse.event_log.outbox.stream import Unavailable
from starpulse.event_log.wakes.wake import StopEvent
from starpulse.harness.adapters.inbound.claude_code import configured
from starpulse.harness.adapters.inbound.telemetry import exported_telemetry
from starpulse.harness.adapters.outbound import step_seconds
from starpulse.harness.model.claude_code_config import OTLP_PORT, ClaudeCode
from starpulse.history.adapters.outbound import skill_cases
from starpulse.history.adapters.outbound.session_ledger import SessionLedger
from starpulse.intake.receiving import core
from starpulse.intake.telemetry import otel
from starpulse.runtime.collaborators import buckets
from starpulse.runtime.collaborators.assembly import write_history_with_events
from starpulse.runtime.config.loading import discover, load
from starpulse.runtime.sessions.reports import receiver_halts

__all__ = ["main"]


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=OTLP_PORT)
    parser.add_argument("--config", type=Path, help="the TOML config whose database holds the event log")
    parser.add_argument(
        "--redactor",
        metavar="MODULE:FUNCTION",
        help="the filter a shell command's text passes through before it is stored; without one only its hash is stored",
    )
    args = parser.parse_args(argv)
    settings = ClaudeCode(args.host, redactor=args.redactor)

    try:
        path = discover(args.config)
        write_history_with_events(path)
        config = load(path)
        log = open_event_log(config.database_url, path)
    except (OSError, ValueError) as exc:
        parser.error(f"{args.config or 'starpulse.toml'}: {exc}")

    url = buckets.url(config)
    try:
        state = buckets.state(config)
        # no board here, so the series are counted by the contexts process
        ledger = SessionLedger(log, buckets.ledgers(config), state, reviewers=config.analytics.reviewers)
        otel.fold(config, log, StopEvent(), exported_telemetry(settings, config.analytics, ledger))
        export, end = otel.publisher(url, config.analytics.eval_attribute)
        core.start(
            url,
            [],
            log.engine,
            host=args.host,
            port=args.port,
            routes=configured(config, log, export, end, state, halted=receiver_halts(config, log.engine)),
            # the fold counts them in this process
            exposition=lambda: (step_seconds.exposition() + skill_cases.exposition()).decode(),
        )
    except (OSError, ValueError, Unavailable) as exc:
        parser.error(str(exc))

    print(f"claude code adapter on {args.host}:{args.port}", flush=True)
    threading.Event().wait()
