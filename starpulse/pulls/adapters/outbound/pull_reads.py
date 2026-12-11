"""The PR store fields no delivery carries, read by the App-signed REST client with `If-None-Match`.

`refresh` reads only what a delivery names (the spec's Field Sources table): a pull request's changed files on `opened`
and `synchronize`, the commits behind its base on `synchronize` and on a `push` to the base, whether it merges on a
`push` to the base that changed one of its files, a base's required contexts on its first pull request and on each
`repository_ruleset`. Each read but `mergeable` sends the stored ETag, so a 304
spends no rate limit and leaves the record as it was; there is no timer. A read GitHub refuses raises `GitHubError`, which fails the
delivery on the queue's bounded backoff.
"""

import json
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from starpulse.github.adapters.outbound.head_reader import GitHubReader
from starpulse.github.adapters.outbound.rest import MERGEABLE, Client, GitHubError, Reply, Transport
from starpulse.github.model.checks import required_of, rollup
from starpulse.github.model.cursor import Cursor
from starpulse.github.model.delivery import Delivery
from starpulse.github.model.reconcile import epoch
from starpulse.github.ports.cursor import Cursors
from starpulse.pulls.adapters.outbound.pull_events import REPORT_RESULTS, bare_detail
from starpulse.pulls.adapters.outbound.pulls import PullStore
from starpulse.pulls.model.required import rollup_state, with_missing

__all__ = [
    "PULL_READS",
    "READ_EVENTS",
    "Judged",
    "KeptReader",
    "PullReads",
    "kept_required",
    "refresh",
    "settle_checks",
]

#: What hears a mergeability a push to a base read for an open pull request: the record, GitHub's answer, the base tip.
Judged = Callable[[dict[str, Any], str, str], None]

#: The deliveries that name a read; a `pull_request` one reads only for an action in `PULL_READS`.
READ_EVENTS = frozenset({"push", "repository_ruleset", "pull_request"})
#: The `pull_request` actions that read: a new head's files and its distance behind the base.
PULL_READS = frozenset({"opened", "synchronize"})

#: GitHub's page size, and the pages of a pull request's files: its listing stops at 3000.
_PAGE = 100
_FILES_PAGES = 30
_RULE_PAGES = 5
_HEADS = "refs/heads/"
#: GitHub lists at most 20 commits of a push: one with that many may have changed more paths than it names.
_PUSH_COMMITS = 20


class PullReads:
    """Reads over `client`, keeping each read's ETag (and a base's required contexts) in `etags`."""

    def __init__(self, client: Client, etags: Cursors) -> None:
        self._client, self._etags = client, etags

    def _read(self, path: str, etag: str | None, pages: int = 1) -> tuple[Reply, list[dict[str, Any]]] | None:
        """Up to `pages` pages of `path`, the first sent with `etag`; None when GitHub answers 304. No page past the
        last asked for is requested, since a compare always links a next page of commits."""
        first = reply = self._client("GET", path, etag)
        if first.status == 304:
            return None
        items: list[dict[str, Any]] = []
        for page in range(1, pages + 1):
            if reply.status != 200:
                raise GitHubError(reply.status, path)
            items += reply.body.get("items", [])
            if reply.next is None or page == pages:
                break
            reply = self._client("GET", reply.next, None)
        return first, items

    def files(
        self, repository: str, number: int, held: list[str] | None, save: Callable[[list[str] | None], bool]
    ) -> None:
        """Pass `save` the paths pull request `number` changes (None when the listing is cut at its cap), and keep the
        ETag only once it says it saved them: a failed or skipped save leaves the prior ETag, so the read repeats.
        Nothing is saved when GitHub answers 304."""
        name = f"files:{repository}#{number}"
        path = f"/repos/{repository}/pulls/{number}/files?per_page={_PAGE}"
        stored = self._etags.get(name)
        got = self._read(path, stored.etag if stored and held is not None else None, _FILES_PAGES)
        if got is None:
            return
        first, items = got
        if save(None if len(items) >= _PAGE * _FILES_PAGES else [item["filename"] for item in items]):
            self._etags.put(name, Cursor("", first.etag))

    def behind(
        self, repository: str, number: int, head: str, base: str, held: int | None, save: Callable[[int], bool]
    ) -> None:
        """Pass `save` the commits `base` has that `head` lacks, keeping the ETag only once it says it saved them;
        nothing is saved when GitHub answers 304."""
        name = f"behind:{repository}#{number}"
        path = f"/repos/{repository}/compare/{head}...{base}?per_page=1"
        stored = self._etags.get(name)
        got = self._read(path, stored.etag if stored and held is not None else None)
        if got is None:
            return
        first, _ = got
        if save(first.body["ahead_by"]):
            self._etags.put(name, Cursor("", first.etag))

    def mergeable(self, repository: str, number: int, head: str) -> str | None:
        """GitHub's answer whether pull request `number` at `head` merges into its base now; None while GitHub still
        computes it, which the first read after a base push starts, or when it answers for another head."""
        path = f"/repos/{repository}/pulls/{number}"
        reply = self._client("GET", path, None)
        if reply.status != 200:
            raise GitHubError(reply.status, path)
        if (reply.body.get("head") or {}).get("sha") != head:
            return None
        return MERGEABLE.get(reply.body.get("mergeable"))

    def required(self, repository: str, base: str, force: bool) -> frozenset[str]:
        """The contexts the rules of `base` require; without `force` a base read before makes no request."""
        name = _required_name(repository, base)
        stored = self._etags.get(name)
        if stored and not force:
            return frozenset(json.loads(stored.value))
        path = f"/repos/{repository}/rules/branches/{base}?per_page={_PAGE}"
        got = self._read(path, stored.etag if stored else None, _RULE_PAGES)
        if got is None:
            return frozenset(json.loads(stored.value)) if stored else frozenset()
        first, items = got
        contexts = required_of(items)
        self._etags.put(name, Cursor(json.dumps(sorted(contexts)), first.etag))
        return contexts


def _required_name(repository: str, base: str) -> str:
    return f"required:{repository}:{base}"


def kept_required(etags: Cursors, repository: str, base: str) -> frozenset[str]:
    """The contexts `PullReads.required` last read for `base`, with no request; empty when it never read them."""
    stored = etags.get(_required_name(repository, base))
    return frozenset(json.loads(stored.value)) if stored else frozenset()


class KeptReader(GitHubReader):
    """A head reader over `transport` whose required set is the one `reads` keeps for a base: read once, then again only
    on a `repository_ruleset` delivery (`refresh`), so a head's rollup spends no rules read."""

    def __init__(self, transport: Transport, reads: PullReads) -> None:
        super().__init__(transport)
        self._reads = reads

    def required(self, repository: str, base: str) -> frozenset[str]:
        return self._reads.required(repository, base, force=False)


def _detailed(store: PullStore, repository: str, number: int, now: float) -> dict[str, Any]:
    (record,) = store.find(repository, number, detailed=True)
    return record | {"detail": record["detail"] or bare_detail(now)}


def _amend(store: PullStore, record: dict[str, Any], change: Callable[[dict[str, Any]], dict[str, Any]]) -> bool:
    """Apply `change`'s fields to the record held now, unless its head or base is no longer `record`'s, which a read
    made for the old one must not write; True when it saved."""

    def apply(current: dict[str, Any] | None) -> dict[str, Any] | None:
        if current is None or any(current[name] != record[name] for name in ("headRefOid", "baseRefName")):
            return None
        return current | change(current)

    return store.amend(record["repo"], record["number"], apply)


def _put(store: PullStore, record: dict[str, Any], **fields: Any) -> bool:
    return _amend(store, record, lambda current: {"detail": (current["detail"] or record["detail"]) | fields})


def _behind(store: PullStore, reads: PullReads, record: dict[str, Any], head: str, base: str) -> None:
    held = record["detail"].get("behindMain")
    reads.behind(
        record["repo"], record["number"], head, base, held, lambda behind: _put(store, record, behindMain=behind)
    )


def _judged(store: PullStore, reads: PullReads, record: dict[str, Any], tip: str, heard: Judged | None) -> bool:
    """Store GitHub's answer whether `record` merges into the base at `tip`, with the head and tip it judged
    (`mergeableAt`), so the task actor takes it instead of asking again; False while GitHub still computes it. `heard`
    is told the answer first, so a refusal leaves the record holding the old one and the read repeats."""
    answer = reads.mergeable(record["repo"], record["number"], record["headRefOid"])
    if answer:
        if heard is not None:
            heard(record, answer, tip)
        judged = [record["headRefOid"], tip]
        _amend(
            store,
            record,
            lambda current: {
                "mergeable": answer,
                "detail": (current["detail"] or record["detail"]) | {"mergeableAt": judged},
            },
        )
    return answer is not None


def _requiring(store: PullStore, record: dict[str, Any], contexts: frozenset[str], now: float) -> None:
    def change(current: dict[str, Any]) -> dict[str, Any]:
        kept = [check for check in current["requiredChecks"] if check["name"] in contexts]
        added = with_missing(kept, (check["name"] for check in kept), sorted(contexts))
        checks = sorted(added, key=lambda check: check["name"])
        if {check["name"] for check in checks} == {check["name"] for check in current["requiredChecks"]}:
            return {"requiredChecks": checks}
        # the rollup counted the old contexts: a newer one of the new set outvotes it in `PullStore._guarded`
        return {
            "requiredChecks": checks,
            "rollup": {"sha": current["headRefOid"], "state": rollup_state(checks), "at": now},
        }

    _amend(store, record, change)


def _pushed(delivery: Delivery) -> frozenset[str] | None:
    """The paths a push to a branch changed, None when it does not list them all: a rewritten branch, a capped commit list
    or a commit naming no path (a merge commit)."""
    body = json.loads(delivery.body)
    commits = body.get("commits") or []
    if body.get("forced") or body.get("deleted") or not commits or len(commits) >= _PUSH_COMMITS:
        return None
    paths = [
        frozenset(path for key in ("added", "modified", "removed") for path in commit.get(key, ()))
        for commit in commits
    ]
    return None if not all(paths) else frozenset().union(*paths)


def refresh(
    store: PullStore,
    reads: PullReads,
    delivery: Delivery,
    now: float,
    burst: Sequence[Delivery] = (),
    heard: Judged | None = None,
) -> None:
    """Make the reads `delivery` names and save what they returned in the pull requests' records. Raises `LookupError` for a
    pull request delivery whose head or base the record does not hold yet, so the queue retries it once the write lands; one
    a later delivery superseded returns with no read. `burst` is the earlier pushes to the same branch that this one stands
    in for: a pull request whose files none of them changed keeps the tip its mergeability was judged at (`mergeBase`).
    `heard` hears each mergeability a push read, before it is stored."""
    body = json.loads(delivery.body)
    repository = delivery.repository
    if delivery.event == "pull_request":
        pull: Mapping[str, Any] = body["pull_request"]
        record = _detailed(store, repository, pull["number"], now)
        if (record["headRefOid"], record["baseRefName"]) != (pull["head"]["sha"], pull["base"]["ref"]):
            seen = record["detail"].get("deliveredAt")
            if seen and epoch(pull["updated_at"]) < epoch(seen):
                return  # a later push superseded this head: its own delivery reads the record's current one
            raise LookupError(f"{repository}#{pull['number']} does not hold the head and base this delivery names yet")
        _put(store, record, baseOid=pull["base"]["sha"], mergeBase=pull["base"]["sha"])
        held = record["detail"].get("files")
        reads.files(repository, pull["number"], held, lambda files: _put(store, record, files=files))
        reads.required(repository, record["baseRefName"], force=False)
        if delivery.action == "synchronize":
            _behind(store, reads, record, record["headRefOid"], record["baseRefName"])
    elif delivery.event == "push":
        base = str(body.get("ref", "")).removeprefix(_HEADS)
        pushes = [_pushed(push) for push in (delivery, *burst)]
        changed = None if None in pushes else frozenset().union(*pushes)
        records = []
        for open_pull in store.find(repository, state="OPEN"):
            if open_pull["baseRefName"] == base and open_pull["headRefOid"]:
                record = _detailed(store, repository, open_pull["number"], now)
                files = record["detail"].get("files")
                moved = changed is None or files is None or not changed.isdisjoint(files)
                # `judgingAt` tells the task actor this read is coming, so it waits for it instead of asking GitHub itself
                judging = {"mergeBase": body["after"], "judgingAt": [record["headRefOid"], body["after"]]}
                _put(store, record, baseOid=body["after"], **(judging if moved else {}))
                records.append((record, moved))
        # a read GitHub refuses fails the delivery here, after every tip is saved, so its retry judges none by less;
        # GitHub sends no event when a base push turns a pull request conflicting, so each one the push moved is read
        tip = body["after"]
        unjudged = [record for record, moved in records if moved and not _judged(store, reads, record, tip, heard)]
        for record, _ in records:
            _behind(store, reads, record, record["headRefOid"], base)
        for record in unjudged:  # the first read set GitHub computing, which the compares gave time to finish
            _judged(store, reads, record, tip, heard)
    elif delivery.event == "repository_ruleset":
        opened = store.find(repository, state="OPEN")
        default = (body.get("repository") or {}).get("default_branch")  # MainGreen reads it, open pull requests or none
        for base in sorted({pull["baseRefName"] for pull in opened} | ({default} if default else set())):
            contexts = reads.required(repository, base, force=True)
            for open_pull in opened:
                if open_pull["baseRefName"] == base:
                    _requiring(store, open_pull, contexts, now)


def settle_checks(store: PullStore, reader: GitHubReader, record: dict[str, Any], now: float) -> None:
    """Store the checks of `record`'s head, read from GitHub when the record has no rollup, as GitHub reads them now: each required check's result and the rollup.
    The pull request read for them also clears a draft flag GitHub no longer holds; it never sets one, which only a delivery does."""
    pull = reader.pull(record["repo"], record["number"])
    head = record["headRefOid"] or pull["head"]["sha"]
    required = reader.required(record["repo"], record["baseRefName"])
    results = reader.results(record["repo"], head, required)
    posted = [{"name": name, "result": REPORT_RESULTS[results[name]]} for name in sorted(required) if name in results]
    checks = sorted(
        with_missing(posted, (check["name"] for check in posted), required), key=lambda check: check["name"]
    )
    state = rollup(required, results)

    def settled(current: dict[str, Any]) -> dict[str, Any]:
        ready = not pull["draft"] and current["fetchedAt"] <= now  # a delivery since the read began is newer than it
        return {"headRefOid": head, "requiredChecks": checks, "rollup": {"sha": head, "state": state, "at": now}} | (
            {"isDraft": False} if ready else {}
        )

    _amend(store, record, settled)
