"""Intake's write rules: the settings each kind of adapter can run."""

def settings_fault(adapter: str, settings: str) -> str | None:
    """What stops the kind `adapter` running `settings` (JSON), None when it can."""
