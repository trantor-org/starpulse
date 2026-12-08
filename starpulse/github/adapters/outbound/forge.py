"""The GitHub adapter of the forge write port."""

from starpulse.github.adapters.outbound.rest import GitHubError, Transport

__all__ = ["GitHubForge"]


class GitHubForge:
    """Writes to GitHub through a signed-in `Transport`; a refusal raises `GitHubError`."""

    def __init__(self, transport: Transport) -> None:
        self._send = transport

    def _call(self, method: str, path: str, body: dict | None = None) -> dict:
        status, answer = self._send(method, path, body)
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
        self._call("PUT", f"/repos/{repo}/pulls/{number}/merge", {"merge_method": "squash"})

    def unmerged_branches(self, repo: str, prefix: str) -> list[str]:
        default = self._call("GET", f"/repos/{repo}")["default_branch"]
        refs = self._call("GET", f"/repos/{repo}/git/matching-refs/heads/{prefix}?per_page=100").get("items", [])
        branches = [each["ref"].removeprefix("refs/heads/") for each in refs]
        return [
            branch
            for branch in branches
            if self._call("GET", f"/repos/{repo}/compare/{default}...{branch}").get("ahead_by", 0)
        ]
