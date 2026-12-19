"""The PR store fields no delivery carries, read by the App-signed REST client with `If-None-Match`.

`refresh` reads only what a delivery names (the spec's Field Sources table): a pull request's changed files on `opened`
and `synchronize`, the commits behind its base on `synchronize`, and on a `push` to the base that changed one of its
files those commits and whether it merges (the latter once per head and base tip, so a redelivery reads only those still
unanswered), a base's required contexts on its first pull request and on each `repository_ruleset`. Each read sends
the stored ETag (`mergeable` only for an answer GitHub has given, never for one still computing), so a 304
spends no rate limit and leaves the record as it was; there is no timer. A read GitHub refuses raises `GitHubError`, which fails the
delivery on the queue's bounded backoff, as does a push after which GitHub has not said whether a pull request it moved
merges. A push's compare GitHub answers 404 is the exception: a retry gets the same answer, so the
pull request is read and, when GitHub reports it over, stored ended.
"""

import json
import logging
import time
from collections.abc import Callable, Mapping, Sequence
from functools import partial
from operator import itemgetter
from typing import Any

from starpulse.github.adapters.outbound.head_reader import GitHubReader
from starpulse.github.adapters.outbound.rest import MERGEABLE, Client, GitHubError, Reply, Transport
from starpulse.github.model.checks import HeadRequired, no_head_checks, required_of, rollup
from starpulse.github.model.cursor import Cursor
from starpulse.github.model.delivery import Delivery
from starpulse.github.model.reconcile import epoch
from starpulse.github.model.records import REPORT_RESULTS
from starpulse.github.model.required import rollup_state, with_missing
from starpulse.github.ports.cursor import Cursors
from starpulse.pulls.adapters.outbound.pulls import PullStore
from starpulse.pulls.model.verdict import READ_CHECKS, bare_detail, verdict_said

__all__ = [
    "PULL_READS",
    "READ_EVENTS",
    "Ended",
    "Judged",
    "KeptReader",
    "PullReads",
    "kept_required",
    "refresh",
    "settle_checks",
]

logger = logging.getLogger(__name__)

#: What hears a mergeability a push to a base read for an open pull request: the record, GitHub's answer, the base tip.
Judged = Callable[[dict[str, Any], str, str], None]
#: What hears that a read found an open record's pull request merged or closed: the record, GitHub's pull request.
Ended = Callable[[dict[str, Any], Mapping[str, Any]], None]

#: The deliveries that name a read; a `pull_request` one reads only for an action in `PULL_READS`.
READ_EVENTS = frozenset({"push", "repository_ruleset", "pull_request"})
#: The `pull_request` actions that read: a new head's files and its distance behind the base.
PULL_READS = frozenset({"opened", "synchronize"})

#: GitHub's page size, and the pages of a pull request's files: its listing stops at 3000.
_PAGE = 100
_FILES_PAGES = 30
_RULE_PAGES = 5
_HEADS = "refs/heads/"
#: Seconds after a push to a base before a `MERGEABLE` answer counts: GitHub serves its answer from before the push until
#: it has marked it out of date. A conflict counts at once.
_MERGEABLE_SETTLE_S = 60.0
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
        self, repository: str, number: int, held: list[str] | None, save: Callable[[list[str] | None, list[str]], bool]
    ) -> None:
        """Pass `save` the paths pull request `number` changes (None when the listing is cut at its cap) and the paths it
        renames away from, and keep the
        ETag only once it says it saved them: a failed or skipped save leaves the prior ETag, so the read repeats.
        Nothing is saved when GitHub answers 304."""
        name = f"files:{repository}#{number}"
        path = f"/repos/{repository}/pulls/{number}/files?per_page={_PAGE}"
        stored = self._etags.get(name)
        got = self._read(path, stored.etag if stored and held is not None else None, _FILES_PAGES)
        if got is None:
            return
        first, items = got
        cut = len(items) >= _PAGE * _FILES_PAGES
        if save(
            None if cut else [item["filename"] for item in items],
            [item["previous_filename"] for item in items if "previous_filename" in item],
        ):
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

    def mergeable(
        self, repository: str, number: int, head: str, ended: Callable[[Mapping[str, Any]], None]
    ) -> str | None:
        """GitHub's answer whether pull request `number` at `head` merges into its base now; None while GitHub still
        computes it, which the first read after a base push starts, or when it answers for another head. A pull request
        GitHub reports merged or closed has no answer and is passed to `ended`. An answer GitHub has given is read again
        with its ETag, so a repeat of it (a retried push, a `MERGEABLE` waiting out its settle window) spends no rate
        limit; one still computing never is, so a 304 cannot hold it."""
        name, path = f"mergeable:{repository}#{number}", f"/repos/{repository}/pulls/{number}"
        stored = self._etags.get(name)
        held = json.loads(stored.value) if stored else [None, None]  # [head, GitHub's `mergeable`]
        reply = self._client("GET", path, stored.etag if stored and held[1] is not None else None)
        if reply.status == 304:
            return MERGEABLE.get(held[1]) if held[0] == head else None
        if reply.status != 200:
            raise GitHubError(reply.status, path)
        if reply.body.get("merged") or reply.body.get("state") == "closed":
            ended(reply.body)
            return None
        answered = [(reply.body.get("head") or {}).get("sha"), reply.body.get("mergeable")]
        self._etags.put(name, Cursor(json.dumps(answered), reply.etag))
        return MERGEABLE.get(answered[1]) if answered[0] == head else None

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
    on a `repository_ruleset` delivery (`refresh`), so a head's rollup spends no rules read. With `fresh` it asks GitHub
    each time instead, sending the kept ETag so a set that has not changed spends none either."""

    def __init__(self, transport: Transport, reads: PullReads, *, fresh: bool = False) -> None:
        super().__init__(transport)
        self._reads, self._fresh = reads, fresh

    def required(self, repository: str, base: str) -> frozenset[str]:
        return self._reads.required(repository, base, force=self._fresh)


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


def _judged_checks(current: dict[str, Any], checks: list[dict[str, str]], state: str, at: float) -> dict[str, Any]:
    """The verdict a record holds, told what a read at `at` says of its head's checks: the task actor waits on the
    verdict, and no event follows a read. A record no event has judged holds none: its verdict is read off its fields."""
    head = current["headRefOid"]

    def say(verdict: dict[str, Any]) -> dict[str, Any]:
        if verdict["head"] and verdict["head"] != head:
            return {}  # a push has named a newer head than the one read
        finished = all(check["result"] in {"pass", "failing"} for check in checks)
        settled = state == "passed" or state == "failing" and finished
        return {"head": head, "checks": READ_CHECKS[state], "settled": settled}

    return verdict_said(current, at, say) if current.get("verdict") else {}


def _behind(store: PullStore, reads: PullReads, record: dict[str, Any], head: str, base: str) -> None:
    held = record["detail"].get("behindMain")
    reads.behind(
        record["repo"], record["number"], head, base, held, lambda behind: _put(store, record, behindMain=behind)
    )


def _judged(
    store: PullStore,
    reads: PullReads,
    record: dict[str, Any],
    tip: str,
    settled: bool,
    heard: Judged | None,
    ended: Ended,
) -> bool:
    """Store GitHub's answer whether `record` merges into the base at `tip`, with the head and tip it judged
    (`mergeableAt`), so the task actor takes it instead of asking again; False while GitHub still computes it, and for a
    `MERGEABLE` read before the push is `settled`. `heard` is told the answer first, so a refusal leaves the record
    holding the old one and the read repeats. A record that holds the answer for this head and tip is read no more."""
    judged = [record["headRefOid"], tip]
    if record["detail"].get("mergeableAt") == judged and record["mergeable"] in ("MERGEABLE", "CONFLICTING"):
        return True
    answer = reads.mergeable(record["repo"], record["number"], record["headRefOid"], partial(ended, record))
    if answer == "MERGEABLE" and not settled:
        return False
    if answer:
        if heard is not None:
            heard(record, answer, tip)
        _amend(
            store,
            record,
            lambda current: {
                "mergeable": answer,
                "detail": (current["detail"] or record["detail"]) | {"mergeableAt": judged},
            },
        )
    return answer is not None


def _compared(store: PullStore, reads: PullReads, record: dict[str, Any], base: str, ended: Ended) -> None:
    """Read `record`'s commits behind `base`. A 404 says GitHub no longer has its head, which no retry changes: the pull
    request is read, and stored ended when GitHub says so, instead of failing every other read of the delivery."""
    try:
        _behind(store, reads, record, record["headRefOid"], base)
    except GitHubError as error:
        if error.status != 404:
            raise
        logger.warning(
            "github pulls: %s#%s: GitHub answered 404 for its compare, reading it", record["repo"], record["number"]
        )
        reads.mergeable(record["repo"], record["number"], record["headRefOid"], partial(ended, record))


def _requiring(store: PullStore, record: dict[str, Any], contexts: frozenset[str], now: float) -> None:
    def change(current: dict[str, Any]) -> dict[str, Any]:
        kept = [check for check in current["requiredChecks"] if check["name"] in contexts]
        added = with_missing(kept, (check["name"] for check in kept), sorted(contexts))
        checks = sorted(added, key=lambda check: check["name"])
        if {check["name"] for check in checks} == {check["name"] for check in current["requiredChecks"]}:
            return {"requiredChecks": checks}
        # the rollup counted the old contexts: a newer one of the new set outvotes it in `GitHubPulls._guarded`
        state = rollup_state(checks)
        return {
            "requiredChecks": checks,
            "rollup": {"sha": current["headRefOid"], "state": state, "at": now},
        } | _judged_checks(current, checks, state, now)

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
    ended: Ended = lambda _record, _pull: None,
    clock: Callable[[], float] = time.time,
    head_required: HeadRequired = no_head_checks,
) -> None:
    """Make the reads `delivery` names and save what they returned in the pull requests' records. Raises `LookupError` so the
    queue retries the delivery: for a pull request delivery whose head or base the record does not hold yet, and for a push
    after which GitHub has not said whether a pull request it moved merges, a `MERGEABLE` read within
    `_MERGEABLE_SETTLE_S` of the push not counting. A delivery a later one superseded returns with
    no read. `burst` is the earlier pushes to the same branch that this one stands
    in for: a pull request whose files none of them changed keeps the tip its mergeability was judged at (`mergeBase`).
    `heard` hears each mergeability a push read, before it is stored, and `ended` each open record GitHub reports over.
    A push redelivered after a newer one applied reads at the newer tip and rolls none back."""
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
        held = (
            record["detail"].get("files") if "renamedFrom" in record["detail"] else None
        )  # None re-reads without the ETag
        reads.files(
            repository,
            pull["number"],
            held,
            lambda files, renamed: _put(store, record, files=files, renamedFrom=renamed),
        )
        reads.required(repository, record["baseRefName"], force=False)
        if delivery.action == "synchronize":
            _behind(store, reads, record, record["headRefOid"], record["baseRefName"])
        # a new head leaves the conflict verdict unknown until this answer: GitHub computes it on the first read
        closed: list[int] = []  # a pull request GitHub reports over will never be judged: no retry changes that

        def end_pull(over: dict[str, Any], body: Mapping[str, Any]) -> None:
            closed.append(over["number"])
            ended(over, body)

        if (
            heard is not None
            and not _judged(store, reads, record, pull["base"]["sha"], True, heard, end_pull)
            and not closed
        ):
            raise LookupError(f"{repository}#{pull['number']}: GitHub has not judged whether the new head merges")
    elif delivery.event == "push":
        base = str(body.get("ref", "")).removeprefix(_HEADS)
        pushes = [_pushed(push) for push in (delivery, *burst)]
        changed = None if None in pushes else frozenset().union(*pushes)
        records = [
            _detailed(store, repository, open_pull["number"], now)
            for open_pull in store.find(repository, state="OPEN")
            if open_pull["baseRefName"] == base and open_pull["headRefOid"]
        ]
        # [push time, tip before, tip]: a redelivery judges at the newest tip any record holds, never rolling one back
        this: list[Any] = [(body.get("repository") or {}).get("pushed_at") or 0, body.get("before"), body["after"]]
        held = [record["detail"]["basePush"] for record in records if "basePush" in record["detail"]]
        later = [seen for seen in held if seen[0] > this[0] or seen[1] == body["after"]]  # or the same second
        newest = max(later, key=itemgetter(0), default=this)
        tip, judged = newest[2], []
        for record in records:
            files = record["detail"].get("files")
            renamed = (
                record["detail"].get("renamedFrom") or ()
            )  # kept apart from `files`, which its readers take as current paths
            moved = changed is None or files is None or not changed.isdisjoint((*files, *renamed))
            # `judgingAt` tells the task actor this read is coming, so it waits for it instead of asking GitHub itself
            judging = {"mergeBase": tip, "judgingAt": [record["headRefOid"], tip]}
            _put(store, record, baseOid=tip, basePush=newest, **(judging if moved else {}))
            if moved:
                judged.append(record)
        # a read GitHub refuses fails the delivery here, after every tip is saved, so its retry judges none by less;
        # GitHub sends no event when a base push turns a pull request conflicting, so each one the push moved is read
        over: set[int] = set()

        def end(record: dict[str, Any], pull: Mapping[str, Any]) -> None:
            over.add(record["number"])
            ended(record, pull)

        def answered(record: dict[str, Any]) -> bool:
            settled = clock() - newest[0] >= _MERGEABLE_SETTLE_S
            return _judged(store, reads, record, tip, settled, heard, end)

        unjudged = [record for record in judged if not answered(record)]
        for record in judged:
            if record["number"] not in over:
                _compared(store, reads, record, base, end)
        computing = [  # the first read set GitHub computing, which the compares gave time to finish
            record for record in unjudged if record["number"] not in over and not answered(record)
        ]
        # no later event reads these again, so the queue delivers this push until GitHub has answered for each
        if waiting := [f"#{record['number']}" for record in computing if record["number"] not in over]:
            raise LookupError(f"{repository}: GitHub has not judged whether {', '.join(waiting)} merges into {base}")
    elif delivery.event == "repository_ruleset":
        opened = store.find(repository, state="OPEN")
        default = (body.get("repository") or {}).get("default_branch")  # MainGreen reads it, open pull requests or none
        for base in sorted({pull["baseRefName"] for pull in opened} | ({default} if default else set())):
            contexts = reads.required(repository, base, force=True)
            for open_pull in opened:
                if open_pull["baseRefName"] == base:
                    named = head_required(repository, open_pull["headRefName"] or "")
                    _requiring(store, open_pull, contexts | named, now)


def settle_checks(
    store: PullStore,
    reader: GitHubReader,
    record: dict[str, Any],
    now: float,
    head_required: HeadRequired = no_head_checks,
) -> None:
    """Store the checks of `record`'s head, read from GitHub when the record has no rollup, as GitHub reads them now: each required check's result and the rollup.
    The pull request read for them also clears a draft flag GitHub no longer holds; it never sets one, which only a delivery does."""
    pull = reader.pull(record["repo"], record["number"])
    head = record["headRefOid"] or pull["head"]["sha"]
    required = reader.required(record["repo"], record["baseRefName"])
    required |= head_required(record["repo"], pull["head"].get("ref", ""))
    results = reader.results(record["repo"], head, required)
    posted = [{"name": name, "result": REPORT_RESULTS[results[name]]} for name in sorted(required) if name in results]
    checks = sorted(
        with_missing(posted, (check["name"] for check in posted), required), key=lambda check: check["name"]
    )
    state = rollup(required, results)

    def settled(current: dict[str, Any]) -> dict[str, Any]:
        ready = not pull["draft"] and current["fetchedAt"] <= now  # a delivery since the read began is newer than it
        read = {"headRefOid": head, "requiredChecks": checks, "rollup": {"sha": head, "state": state, "at": now}}
        judged = _judged_checks(current | read, checks, state, now)
        return read | judged | ({"isDraft": False} if ready else {})

    _amend(store, record, settled)
