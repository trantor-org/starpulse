"""The GitHub App installation token a pull request merge signs in with, so GitHub holds the merge to the ruleset: an
organization owner's own token would bypass a required check that is still pending."""

from collections.abc import Callable

from starpulse.github.adapters.outbound.rest import GitHubError, Transport, get

__all__ = ["installation_token"]


def installation_token(as_app: Callable[[], Transport], repo: str) -> str:
    """A fresh installation token of the App for `repo`. `as_app` is a transport signed in with the App's JWT; an App that
    is not configured, or a refusal, raises `GitHubError`."""
    try:
        app = as_app()
    except RuntimeError as exc:
        raise GitHubError(401, f"/repos/{repo}/installation", str(exc)) from exc
    minting = f"/app/installations/{get(app, f'/repos/{repo}/installation')['id']}/access_tokens"
    status, answer = app("POST", minting, None)
    if status != 201:
        raise GitHubError(status, minting)
    return answer["token"]
