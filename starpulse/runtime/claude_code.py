"""The Claude Code adapter's entry point, `python -m starpulse.runtime.claude_code`: `starpulse.harness_telemetry.adapters.inbound.claude_code` given the runtime's config loader."""

from pathlib import Path

from starpulse.harness_telemetry.adapters.inbound.claude_code import main as _main
from starpulse.runtime.assembly import write_history_with_events
from starpulse.runtime.config import Config, discover, load

__all__ = ["main"]


def _load(path: Path | None) -> Config:
    write_history_with_events(path)
    return load(path)


def main(argv: list[str] | None = None) -> None:
    _main(argv, discover=discover, load=_load)


if __name__ == "__main__":
    main()
