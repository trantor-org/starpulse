"""What the GitHub Actions adapter asks of GitHub: a signed-in transport to its REST API, which `runtime` hands in, and the
read, the error and the repository name that go with one."""

import re
from collections.abc import Callable

__all__ = ["Connect", "GitHubError", "Transport", "get", "repo_of"]

#: `(method, path, body)` to the GitHub REST API, answered with the HTTP status and the decoded body.
Transport = Callable[[str, str, dict | None], tuple[int, dict]]
#: A transport signed in with the token, when there is one.
Connect = Callable[[str | None], Transport]


class GitHubError(OSError):
    """GitHub answered a read with a status other than 200."""

    def __init__(self, status: int, path: str, message: str | None = None) -> None:
        super().__init__(message or f"GitHub answered HTTP {status} for {path}")
        self.status = status


def get(transport: Transport, path: str) -> dict:
    status, body = transport("GET", path, None)
    if status != 200:
        raise GitHubError(status, path)
    return body


_REPO = re.compile(r"(?:https://github\.com/)?([\w.-]+)/([\w.-]+?)(?:\.git)?/?")


def repo_of(url: str) -> str:
    """`owner/name` of the repository `url` names, as `owner/name` or its github.com address."""
    match = _REPO.fullmatch(url)
    if match is None:
        raise ValueError(f"{url!r} is not a GitHub repository: use owner/name or https://github.com/owner/name")
    return f"{match[1]}/{match[2]}"
