"""The Claude Code adapter's entry point, `python -m starpulse.runtime.claude_code`: `starpulse.harness_telemetry.adapters.inbound.claude_code` given the runtime's config loader."""

from pathlib import Path

from starpulse.event_log.event_log import EventLog
from starpulse.flow_metrics.adapters.outbound.session_ledger import SessionLedger
from starpulse.harness_telemetry.adapters.inbound.claude_code import main as _main
from starpulse.intake.otel import exports
from starpulse.runtime import buckets
from starpulse.runtime.assembly import write_history_with_events
from starpulse.runtime.config import Config, discover, load

__all__ = ["main"]


def _load(path: Path | None) -> Config:
    write_history_with_events(path)
    return load(path)


def _ledger_of(config: Config, log: EventLog) -> SessionLedger:
    return SessionLedger(
        log, buckets.ledgers(config), buckets.state(config)
    )  # no board here, so the series are counted by the contexts process


def main(argv: list[str] | None = None) -> None:
    _main(argv, discover=discover, load=_load, exports=exports, ledger_of=_ledger_of, state_of=buckets.state)


if __name__ == "__main__":
    main()
