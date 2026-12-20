"""The GitHub adapter of the forge write port."""

from collections.abc import Callable
from typing import Any

from starpulse.github.adapters.outbound.rest import Client, GitHubError, RateLimited, Transport

__all__ = ["GitHubForge"]


class GitHubForge:
    """Writes to GitHub through a signed-in `Transport`; a refusal raises `GitHubError`. A merge is signed in as the App
    instead, since `merger` gives the transport for a repository: the install's own token may be an organization owner's,
    which bypasses a required check still pending. With no `merger` a merge is refused. The branch reads go through
    `reads`, which sends each path's last ETag: a 304 spends no rate limit, so only a changed answer is paid for."""

    def __init__(
        self, transport: Transport, merger: Callable[[str], Transport] | None = None, *, reads: Client
    ) -> None:
        self._send, self._merger, self._reads = transport, merger, reads
        # a repository's default branch, read once: each read spends the shared GitHub budget
        self._default: dict[str, str] = {}
        self._kept: dict[str, tuple[str | None, Any]] = {}  # each branch read's ETag and what was picked from it

    def _call(self, method: str, path: str, body: dict | None = None, send: Transport | None = None) -> dict:
        status, answer = (send or self._send)(method, path, body)
        if status not in (200, 201):
            raise GitHubError(status, path)
        return answer

    def post_status(self, repo: str, sha: str, context: str, state: str, description: str | None) -> None:
        body = {"state": state, "context": context, **({} if description is None else {"description": description})}
        self._call("POST", f"/repos/{repo}/statuses/{sha}", body)

    def close_pull_request(self, repo: str, number: int, comment: str | None) -> None:
        if comment:
            self._call("POST", f"/repos/{repo}/issues/{number}/comments", {"body": comment})
        self._call("PATCH", f"/repos/{repo}/pulls/{number}", {"state": "closed"})

    def merge_pull_request(self, repo: str, number: int) -> None:
        path = f"/repos/{repo}/pulls/{number}/merge"
        if self._merger is None:
            raise GitHubError(401, path, "no GitHub App is configured to sign a merge")
        self._call("PUT", path, {"merge_method": "squash"}, self._merger(repo))

    def unmerged_branches(self, repo: str, prefix: str) -> list[str]:
        if repo not in self._default:
            self._default[repo] = self._call("GET", f"/repos/{repo}")["default_branch"]
        default = self._default[repo]
        branches = self._reread(
            f"/repos/{repo}/git/matching-refs/heads/{prefix}?per_page=100",
            lambda body: [each["ref"].removeprefix("refs/heads/") for each in body.get("items", [])],
        )
        return [
            branch
            for branch in branches
            if self._reread(f"/repos/{repo}/compare/{default}...{branch}", lambda body: body.get("ahead_by", 0))
        ]

    def _reread(self, path: str, pick: Callable[[dict], Any]) -> Any:
        etag, kept = self._kept.get(path, (None, None))
        reply = self._reads("GET", path, etag)
        if reply.status == 304:
            return kept
        if reply.until is not None:
            raise RateLimited(reply.status, path, reply.until)
        if reply.status != 200:
            raise GitHubError(reply.status, path)
        picked = pick(reply.body)
        self._kept[path] = reply.etag, picked
        return picked
