"""`/ingest/github`: what a delivery needs to be held in the `intake` stream, which reads no store."""

from collections.abc import Callable

from starpulse.github.model import delivery as github
from starpulse.github.model.keeps import KEEPS
from starpulse.intake.receiving import routes
from starpulse.intake.receiving.port import Delivery, Refusal

__all__ = ["GitHubRoute"]


class GitHubRoute:
    """`settings` and `secret` are the listener's: the allowlists and the App's webhook secret. `arrived` is called as each
    signed delivery arrives and must not block."""

    name = routes.GITHUB.adapter
    keeps = KEEPS

    def __init__(self, settings: github.GitHub, secret: bytes, arrived: Callable[[], None] | None = None) -> None:
        self._settings, self._secret, self._arrived = settings, secret, arrived

    def verify(self, header: Callable[[str], str | None], body: bytes) -> Delivery | Refusal:
        outcome = github.admit(self._settings, self._secret, header, body)
        if isinstance(outcome, github.Refusal):
            return Refusal(outcome.status, outcome.verdict)
        if self._arrived:
            self._arrived()
        return Delivery(outcome.delivery_id, outcome.event, outcome.repository)
