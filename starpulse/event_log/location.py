"""Where a config keeps its history store, without importing the database stack: `serve` reads it before its first child starts."""

from pathlib import Path

__all__ = ["DEFAULT_FILE", "database_url"]

#: The file a config without `database_url` keeps its history in, beside the config.
DEFAULT_FILE = "starpulse-history.sqlite"


def database_url(configured: str | None, directory: Path) -> str:
    """The configured URL, else a SQLite file `DEFAULT_FILE` in `directory`."""
    return configured or f"sqlite:///{(directory / DEFAULT_FILE).resolve()}"
