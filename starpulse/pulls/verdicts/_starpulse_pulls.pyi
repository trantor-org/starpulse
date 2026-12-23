"""The type stub of Pulls' write rules (`src/lib.rs`): every record is JSON text."""

def admitted(pull: str, held: str | None = None) -> str | None:
    """The pull request as it may be saved over the stored one, None when it may not."""

def unchanged(pull: str, held: str | None = None) -> bool:
    """Whether the stored pull request already is this one."""

def verdict(state: str, fields: str) -> str:
    """The verdict record of a pull request in `state` with these working values."""

def checks_verdict(state: str, read: str) -> str:
    """The checks status of a pull request; `read` is `[checks, head, posted, required]`."""
