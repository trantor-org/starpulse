"""The GitHub adapter of the forge write port."""

from collections.abc import Callable

from starpulse.github.adapters.outbound.rest import GitHubError, Transport

__all__ = ["GitHubForge"]


class GitHubForge:
    """Writes to GitHub through a signed-in `Transport`; a refusal raises `GitHubError`. A merge is signed in as the App
    instead, since `merger` gives the transport for a repository: the install's own token may be an organization owner's,
    which bypasses a required check still pending. With no `merger` a merge is refused."""

    def __init__(self, transport: Transport, merger: Callable[[str], Transport] | None = None) -> None:
        self._send, self._merger = transport, merger
        # a repository's default branch, read once: each read spends the shared GitHub budget
        self._default: dict[str, str] = {}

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
        refs = self._call("GET", f"/repos/{repo}/git/matching-refs/heads/{prefix}?per_page=100").get("items", [])
        branches = [each["ref"].removeprefix("refs/heads/") for each in refs]
        return [
            branch
            for branch in branches
            if self._call("GET", f"/repos/{repo}/compare/{default}...{branch}").get("ahead_by", 0)
        ]
