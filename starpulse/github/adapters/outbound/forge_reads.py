"""The GitHub adapter of the reads port: one pull request's verdicts from GitHub now, and its end posted as the event the
webhook would have produced."""

from typing import Any

from starpulse.contracts.values.pull_values import CheckState, Conflict, ProposalState
from starpulse.github.adapters.outbound.head_reader import GitHubReader
from starpulse.github.adapters.outbound.rest import GitHubError, Transport
from starpulse.github.model.checks import rollup
from starpulse.github.model.events import Fact, cloudevent
from starpulse.github.ports.events import Ingest, Links
from starpulse.pulls.model.verdicts import ReviewThread, Standing, Verdicts
from starpulse.pulls.ports.forge import PullMissing

__all__ = ["GitHubReads"]

#: GitHub's `mergeable`: null while it computes.
_CONFLICT: dict[bool | None, Conflict] = {
    True: Conflict.MERGEABLE,
    False: Conflict.CONFLICTED,
    None: Conflict.UNKNOWN,
}
_THREADS = (
    "query($owner:String!,$name:String!,$number:Int!,$after:String){repository(owner:$owner,name:$name)"
    "{pullRequest(number:$number){reviewThreads(first:100,after:$after)"
    "{pageInfo{hasNextPage endCursor} nodes{isResolved comments(first:1){nodes{fullDatabaseId author{__typename login}}}}}}}}"
)


def _thread(comment: dict[str, Any]) -> ReviewThread:
    author = comment["author"]  # null once its account is deleted
    bot = "[bot]" if author and author["__typename"] == "Bot" else ""  # as a delivery names a bot
    return ReviewThread(str(comment["fullDatabaseId"]), author["login"] + bot if author else None)


def _state(pull: dict[str, Any]) -> ProposalState:
    if pull.get("merged"):
        return ProposalState.MERGED
    return ProposalState.OPEN if pull["state"] == "open" else ProposalState.CLOSED


class GitHubReads:
    """Reads over `transport`, signed in with a token that can read rules, check runs, statuses and pull requests. A
    refused or unreachable read, or an ingest that refuses the end, raises, so the caller asks again."""

    def __init__(self, transport: Transport, ingest: Ingest, links: Links, reader: GitHubReader | None = None) -> None:
        self._transport, self._ingest, self._links = transport, ingest, links
        self._reader = reader or GitHubReader(transport)

    def standing(self, repo: str, number: int) -> Standing:
        pull = self._pull(repo, number)
        self._post_end(repo, number, pull)
        return Standing(_state(pull), pull["head"].get("ref", ""))

    def verdicts(self, repo: str, number: int) -> Verdicts:
        pull = self._pull(repo, number)
        sha = pull["head"]["sha"]
        required = self._reader.required(repo, pull["base"]["ref"])
        results = self._reader.results(repo, sha, required)
        state = _state(pull)
        found = Verdicts(
            state=state,
            draft=bool(pull.get("draft")),
            head_sha=sha,
            head_branch=pull["head"].get("ref", ""),
            checks=rollup(required, results),
            settled=CheckState.PENDING not in {results.get(name, CheckState.PENDING) for name in required},
            conflict=_CONFLICT[pull.get("mergeable")],
            threads=self._threads(repo, number),
            merge_commit=pull.get("merge_commit_sha") if state == ProposalState.MERGED else None,
            merged_at=pull.get("merged_at"),
            base_branch=pull["base"]["ref"],
        )
        self._post_end(repo, number, pull)
        return found

    def _pull(self, repo: str, number: int) -> dict[str, Any]:
        try:
            return self._reader.pull(repo, number)
        except GitHubError as error:
            if error.status == 404:
                raise PullMissing(f"{repo}#{number}") from error
            raise

    def _threads(self, repo: str, number: int) -> tuple[ReviewThread, ...]:
        owner, name = repo.split("/")
        unresolved: list[ReviewThread] = []
        after = None
        while True:
            variables = {"owner": owner, "name": name, "number": number, "after": after}
            status, body = self._transport("POST", "/graphql", {"query": _THREADS, "variables": variables})
            if status != 200 or body.get("errors"):
                raise GitHubError(status, "/graphql", str(body.get("errors", "")))
            page = body["data"]["repository"]["pullRequest"]["reviewThreads"]
            unresolved += [_thread(each["comments"]["nodes"][0]) for each in page["nodes"] if not each["isResolved"]]
            if not page["pageInfo"]["hasNextPage"]:
                return tuple(unresolved)
            after = page["pageInfo"]["endCursor"]

    def _post_end(self, repo: str, number: int, pull: dict[str, Any]) -> None:
        """Post the merge or the close a pull request linked to a task has, keyed as `events.facts_of` keys the delivery."""
        state = _state(pull)
        if state == ProposalState.MERGED and (merge_commit := pull.get("merge_commit_sha")):
            fact = Fact("PR_MERGED", repo, number, merge_commit)
        elif state == ProposalState.CLOSED:
            sha, stamp = pull["head"]["sha"], pull.get("closed_at")
            fact = Fact("PR_CLOSED", repo, number, f"{sha}@{stamp}" if stamp else sha)
        else:
            return
        if (task := self._links.task_for(repo, number)) is None:
            return
        if (status := self._ingest.post(cloudevent(fact, task))) != 201:
            raise OSError(f"{repo}#{number}: the ingest answered {status} to {fact.event}")
