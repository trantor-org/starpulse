"""The GitHub adapter of the forge write port."""

from collections.abc import Callable

from starpulse.github.adapters.outbound.rest import GitHubError, Transport

__all__ = ["GitHubForge"]


class GitHubForge:
    """Writes to GitHub through a signed-in `Transport`; a refusal raises `GitHubError`. A merge is signed in as the App
    instead, since `merger` gives the transport for a repository: the install's own token may be an organization owner's,
    which bypasses a required check still pending. With no `merger` a merge is refused. `refused` hears a merge GitHub
    answers 405, which another merge landing at the same moment causes. `tip` is the base tip the last push heard left;
    one that moved during the call has no later push to wait for, so the merge is made once more at once."""

    def __init__(
        self,
        transport: Transport,
        merger: Callable[[str], Transport] | None = None,
        refused: Callable[[str, int, str], None] = lambda *_: None,
        tip: Callable[[str, int], str | None] = lambda *_: None,
    ) -> None:
        self._send, self._merger, self._refused, self._tip = transport, merger, refused, tip

    def _call(self, method: str, path: str, body: dict | None = None, send: Transport | None = None) -> dict:
        status, answer = (send or self._send)(method, path, body)
        if status not in (200, 201):
            said = f": {message}" if (message := answer.get("message")) else ""
            raise GitHubError(status, path, f"GitHub answered HTTP {status} for {path}{said}")
        return answer

    def post_status(self, repo: str, sha: str, context: str, state: str, description: str | None) -> None:
        body = {"state": state, "context": context, **({} if description is None else {"description": description})}
        self._call("POST", f"/repos/{repo}/statuses/{sha}", body)

    def close_pull_request(self, repo: str, number: int, comment: str | None) -> None:
        if comment:
            self._call("POST", f"/repos/{repo}/issues/{number}/comments", {"body": comment})
        self._call("PATCH", f"/repos/{repo}/pulls/{number}", {"state": "closed"})

    def merge_pull_request(self, repo: str, number: int, head: str) -> None:
        path = f"/repos/{repo}/pulls/{number}/merge"
        if self._merger is None:
            raise GitHubError(401, path, "no GitHub App is configured to sign a merge")
        body = {"merge_method": "squash"} | ({"sha": head} if head else {})
        for again in (False, True):
            before = self._tip(repo, number)
            try:
                self._call("PUT", path, body, self._merger(repo))
                return
            except GitHubError as exc:
                if exc.status != 405:  # a 409 names a head that was replaced, which no retry merges
                    raise
                self._refused(repo, number, head)  # before the tip is read, so a push after it finds the mark
                if again or self._tip(repo, number) == before:
                    raise
