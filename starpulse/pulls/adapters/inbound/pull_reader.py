"""The live reads of a pull request's facts the saved deliveries leave open: its head's checks, whether it merges, its
head and main's health. The task actor asks `record` and gets the stored record with the forge's answer laid over it, or
the stored one while a read is out; it never reads the forge itself.

A head's checks are waited on until its verdict record settles them. What the forge holds of a pull request's per-check
results and mergeability is its adapter's, reached through `ForgeState`; without one there is no live read.

A record no `pull_request` delivery wrote, as a link made after the pull request opened leaves it, takes the forge's
answer to the one ask of whether it ended (`_read_ended`): its draft flag, head and verdicts.

A read that fails is logged and counted in `errors`, and fires no row: the stored record stands. Each await has one
source that sends its end event, and one scheduled event at that source's bound: a head's checks end with a result
delivery, within `CI_BOUND_S`, and a base push's mergeability with the answer `pull_deliveries` reads, within
`JUDGE_BOUND_S`. The end event cancels the bound. A bound that falls reads once, logs the miss as a defect counted in
`misses`, and derives the tasks citing the pull request as the end event would have.

An answer the record holds while its verdict still reads unknown is bounded the same way (`unheard`): the event that moves
the verdict is due within `JUDGE_BOUND_S`, and past it the answer is told to the task actor, which stops waiting on it.
"""

import logging
import math
import threading
from collections import Counter
from collections.abc import Callable
from typing import Any

from starpulse.contracts.values.pull_values import CheckResult, ChecksVerdict, Conflict, ProposalState
from starpulse.pulls.adapters.outbound.pull_requests import PULL_URL, pull_record
from starpulse.pulls.adapters.outbound.pulls import PullStore
from starpulse.pulls.model.verdicts import Verdicts
from starpulse.pulls.ports.forge import ForgeReads, ForgeState, PullMissing, Version

__all__ = ["AWAITS", "CHECKS_AWAIT", "CI_BOUND_S", "JUDGED", "JUDGE_AWAIT", "JUDGE_BOUND_S", "PullReader"]

logger = logging.getLogger("starpulse.pulls.adapters.inbound.task_actor")

#: Seconds before a read that gave no answer (GitHub still computing, or unreachable) is asked again.
RETRY_S = 30.0
#: Times one version's unanswered mergeability is asked again, each wait twice the last: 64 minutes in all, longer than
#: GitHub's hour-long rate limit window. After them only a new head or base tip reads it.
MERGEABLE_RETRIES = 7
#: The mergeability answer for a pull request GitHub reports closed or merged.
ENDED = "ENDED"
#: Seconds a Woodpecker pipeline runs at most: the bound of a head's checks, whose result deliveries end the await.
CI_BOUND_S = 3600.0
#: Seconds `pull_deliveries` takes to store the mergeability after a base push: it reads every open pull request the push
#: moved, one at a time, and retries while GitHub still computes an answer.
JUDGE_BOUND_S = 300.0
#: The deadline key prefix of a head's checks await, then the pull request's URL.
CHECKS_AWAIT = "checks:"
#: The deadline key prefix of a base push's mergeability await, then the pull request's URL.
JUDGE_AWAIT = "judged:"
VERDICT_AWAIT = "verdict:"
AWAITS = (CHECKS_AWAIT, JUDGE_AWAIT, VERDICT_AWAIT)
#: The mergeability answers that settle a pull request; any other value is the forge still computing.
JUDGED = ("MERGEABLE", "CONFLICTING")

HandIn = Callable[..., None]


class PullReader:
    """The reads behind a task actor's pull request facts, and the bound of each await."""

    def __init__(
        self,
        store: PullStore,
        *,
        checks: Callable[[dict[str, Any]], None] | None,
        mergeable: Callable[[str, int], str | None],
        live_head: Callable[[str, int], str | None] | None,
        main_green: Callable[[], str | None] | None,
        clock: Callable[[], float],
        wall: Callable[[], float],
        hand_in: HandIn,
        arm: Callable[[str, float], None],
        cancel: Callable[[str], None],
        later: Callable[..., None],
        derive_main: Callable[[], None],
        forge: ForgeReads | None = None,
        state: ForgeState | None = None,
        read_failed: Callable[[str], None] = lambda _read: None,
        await_missed: Callable[[str], None] = lambda _await: None,
        heard: Callable[[dict[str, Any], str, str], None] = lambda _record, _answer, _tip: None,
    ) -> None:
        #: Told each new answer before it is stored, as a push read tells `Conflicts`; a refusal raises and stores none.
        self._heard = heard
        self._forge = forge
        self._state = state
        self._store, self._checks, self._mergeable, self._live_head = store, checks, mergeable, live_head
        self._main_green, self._clock, self._wall = main_green, clock, wall
        #: Runs a settle and derives the tasks citing a pull request once a read made off the actor's lock has its answer.
        self._hand_in, self._arm, self._cancel, self._later = hand_in, arm, cancel, later
        self._derive_main = derive_main
        #: Reads that failed and awaits whose bound fell with no end event, by what was read; each is also told to
        #: `read_failed` or `await_missed`, which count the series.
        self.errors: Counter[str] = Counter()
        self.misses: Counter[str] = Counter()
        self._read_failed, self._await_missed = read_failed, await_missed
        self._counting = threading.Lock()
        #: Per pull request, the record's and the verdict's head the last checks read was for, and None while it is in
        #: flight, else the required names it stored (None when it failed) and the time the head is read again (never for
        #: a settled head). A head whose verdict has not settled its checks is read once and again after a failed read, a
        #: required-set change or a new head in the verdict: an event lost before it was stored leaves it unsettled.
        self._checked: dict[str, tuple[tuple[str, str], tuple[tuple[str, ...] | None, float] | None]] = {}
        #: Per pull request, the version and verdict head whose answer was posted, until the verdict reads it.
        self._posted: dict[str, tuple[Version, str]] = {}
        #: The head each pull request's checks await has a bound armed for, and when that bound falls.
        self._awaiting: dict[str, tuple[str, float]] = {}
        #: Per pull request, the version GitHub's answer was read for, the answer (None: GitHub still computing, or an
        #: answer a base push's read still owes) and the time it is read again.
        self._settled: dict[str, tuple[Version, str | None, float]] = {}
        #: Per pull request, what its mergeability await's bound reads when it falls.
        self._judging: dict[str, tuple[Version, str, int]] = {}
        #: Per pull request, the version whose stored answer was first seen unheard, and when that wait's bound falls.
        self._unheard: dict[str, tuple[Version, float]] = {}
        #: The mergeability reads of each version that gave no answer.
        self._unanswered: Counter[tuple[str, Version]] = Counter()
        #: The versions whose conflict was confirmed against GitHub's head.
        self._head_read: set[tuple[str, Version]] = set()
        self._reading: set[tuple[str, Version]] = set()
        #: The pull requests this process asked the forge about; `endRead` in a record's detail is the answer "open".
        self._ended_read: set[str] = set()

    @property
    def watches_main(self) -> bool:
        return self._main_green is not None

    def main_green(self) -> str | None:
        """The SHA of main's head when its checks passed, else None; a read that fails is None, logged and counted."""
        if self._main_green is None:
            return None
        try:
            return self._main_green()
        except Exception as error:
            self._failed("main", "main's health", error)
            return None

    def main_checked(self) -> None:
        """A finished checks run on main: take its health again and derive every task that reads it."""
        if forget := getattr(self._main_green, "forget", None):  # a stub green has no cache to drop
            forget()
        self._derive_main()

    def lapsed(self, key: str) -> None:
        """The bound of an await fell: read once, as its end event would have changed the record, and derive."""
        kind, colon, url = key.partition(":")
        lapses = {
            CHECKS_AWAIT: self._checks_lapsed,
            JUDGE_AWAIT: self._judge_lapsed,
            VERDICT_AWAIT: self._verdict_lapsed,
        }
        self._hand_in(url, "bound", lambda: lapses[kind + colon](url))

    def unheard(self, url: str) -> str:
        """For a pull request whose verdict reads unknown whether it merges: GitHub's answer once it has stood for
        `JUDGE_BOUND_S`, as the event that moves the verdict never came, else "". The first call arms that bound."""
        record = self.record(url)
        if self._state is None or not record or not (answer := self._state.mergeability(record)):
            return ""
        version = self._stored_version(url)
        held = self._unheard.get(url)
        if held is None or held[0] != version:  # a push or a new base tip starts a bound of its own
            self._unheard[url] = held = (version, self._wall() + JUDGE_BOUND_S)
            self._arm(VERDICT_AWAIT + url, held[1])
        return answer if self._wall() >= held[1] else ""

    def _stored_version(self, url: str) -> Version:
        assert self._state is not None  # only a wait the forge's state armed asks
        return self._state.version(pull_record(self._store, url, detailed=True) or {})

    def _verdict_lapsed(self, url: str) -> bool:
        record = pull_record(self._store, url)
        if not (record and record["state"] == "OPEN" and record["verdict"]["conflict"] == Conflict.UNKNOWN):
            return False  # it ended, or the event arrived
        if (held := self._unheard.get(url)) is None or held[0] != self._stored_version(url):
            return False  # its answer for the new version arms its own bound
        self._missed("verdict", f"whether {url} merges")
        return True

    def record(self, url: str) -> dict[str, Any] | None:
        """The pull request's stored record, its mergeability the forge's answer for the head and base it is on."""
        record = pull_record(self._store, url)
        if (state := self._state) is None:
            return record
        if (
            record
            and self._checks
            and (self._unsettled(record) or self._draft_passed(record))
            and self._check_due(url, record)
        ):
            self._read_checks(url, record)
        self._await_checks(url, record)
        if record is None and (found := PULL_URL.fullmatch(url)):
            self._read_ended(url, found[1], int(found[2]))
        if not (record and record["state"] == "OPEN"):
            self._stop_judging(url)
            if (held := self._settled.get(url)) and held[1] not in JUDGED:  # a reopen reads it anew, retries and all
                self._settled[url] = (held[0], None, 0.0)
                self._unanswered.pop((url, held[0]), None)
            return record
        detailed = pull_record(self._store, url, detailed=True) or record
        if not state.asked(detailed) or state.undelivered(detailed):
            self._read_ended(url, record["repo"], record["number"])
        version = state.version(detailed)
        settled = self._settled.get(url, ((), None, 0.0))
        if answer := state.judged(detailed, version):
            self._stop_judging(url)
            if self._live_head and answer == "CONFLICTING" and (url, version) not in self._head_read:
                self._read_head(url, version, record["repo"], record["number"])  # its head may have moved unseen
                return state.answered(record, "UNKNOWN")
            self._settled[url] = (version, answer, settled[2])  # the forge's answer for this version, read once
            self._post_stored(url, record["verdict"], detailed, version, answer)
            return record
        judging = state.judging(detailed, version)  # a base push, whose answer the adapter reads
        if settled[0] != version:
            if judging:
                self._settled[url] = (version, None, math.inf)
                self._judging[url] = (version, record["repo"], record["number"])
                self._arm(JUDGE_AWAIT + url, self._wall() + JUDGE_BOUND_S)
            else:
                self._stop_judging(url)
                self._read_mergeable(url, version, record["repo"], record["number"])
            # a stored MERGEABLE may predate the base's tip: unsettled until the forge answers
            return state.answered(record, "UNKNOWN")
        if settled[1] is None and self._clock() >= settled[2]:
            self._read_mergeable(url, version, record["repo"], record["number"])
        if settled[1] in JUDGED:
            return state.answered(record, settled[1])
        if judging or state.stale(detailed, version):  # the stored label judged an older tip
            return state.answered(record, "UNKNOWN")
        return record

    def _failed(self, kind: str, what: str, error: Exception) -> None:
        logger.warning("task actor: cannot read %s: %s", what, error)
        with self._counting:
            self.errors[kind] += 1
        self._read_failed(kind)

    def _missed(self, kind: str, what: str) -> None:
        logger.error("task actor: defect: %s sent no end event within its bound", what)
        with self._counting:
            self.misses[kind] += 1
        self._await_missed(kind)

    def _checks_of(self, record: dict[str, Any]) -> tuple[tuple[str, str], ...]:
        assert self._state is not None  # only a read the forge's state started asks
        return self._state.checks(record)

    def _required_names(self, record: dict[str, Any]) -> tuple[str, ...]:
        return tuple(name for name, _ in self._checks_of(record))

    def _post_stored(
        self, url: str, verdict: dict[str, Any], detailed: dict[str, Any], version: Version, answer: str
    ) -> None:
        """Post the stored answer a verdict reads unknown on, as a corrected head leaves it: no read would, as the
        record already holds it. An answer for another head than the verdict's is not posted."""
        if verdict["conflict"] != Conflict.UNKNOWN:
            self._posted.pop(url, None)
        elif verdict["head"] in ("", version[0]) and self._posted.get(url) != (version, verdict["head"]):
            self._posted[url] = version, verdict["head"]
            threading.Thread(
                target=self._tell, args=(url, detailed, version, answer), name="task-actor-conflict", daemon=True
            ).start()

    def _tell(self, url: str, record: dict[str, Any], version: Version, answer: str) -> None:
        try:
            self._heard(record, answer, version[1] or "")
        except Exception as error:  # the verdict stays unknown: posted again after `RETRY_S`
            self._failed("mergeable", f"whether {url} merges", error)
            self._later(RETRY_S, self._hand_in, url, "conflict retry", lambda: self._posted.pop(url, None))

    def _heads(self, record: dict[str, Any]) -> tuple[str, str]:
        """The head the record is on and the one its verdict names, which a correction moves alone."""
        return self._head(record), record["verdict"]["head"]

    def _check_due(self, url: str, record: dict[str, Any]) -> bool:
        """Whether the checks of the record's and verdict's heads are unread, the last read of them failed `RETRY_S` ago,
        or the base's required set changed since (a ruleset edit rewrites the head verdict to pending); a read in flight
        is not."""
        heads, held = self._checked.get(url, (None, None))
        if heads != self._heads(record):
            return True
        if held is None:
            return False
        names, again = held
        return self._clock() >= again or (names is not None and names != self._required_names(record))

    def _head(self, record: dict[str, Any]) -> str:
        """The head the record is on, which the forge may name ahead of the verdict."""
        assert self._state is not None  # only a read the forge's state started asks
        return self._state.version(record)[0]

    def _unsettled(self, record: dict[str, Any]) -> bool:
        """Whether a ready head's checks are still to be waited on."""
        if record["state"] != "OPEN" or record["verdict"]["draft"]:
            return False
        return not self._head(record) or not record["verdict"]["settled"]

    def _draft_passed(self, record: dict[str, Any]) -> bool:
        """Whether the record is a draft whose head passed, by its verdict or by every required check it lists: its
        `checks` gets no head event and its ready event may never be applied, so only a live read says either."""
        if record["state"] != "OPEN" or not record["verdict"]["draft"]:
            return False
        listed = self._checks_of(record)
        passed = bool(listed) and all(result == CheckResult.PASS for _, result in listed)
        return record["verdict"]["checks"] == ChecksVerdict.PASSED or passed

    def _await_checks(self, url: str, record: dict[str, Any] | None) -> None:
        """Arm the bound of the pending head's result deliveries once; the end of the await cancels it."""
        if self._checks and record and self._unsettled(record):
            head, held = self._head(record), self._awaiting.get(url)
            if held is None or held[0] != head:
                until = self._wall() + CI_BOUND_S
                self._awaiting[url] = head, until
                self._arm(CHECKS_AWAIT + url, until)
        elif self._awaiting.pop(url, None) is not None:
            self._cancel(CHECKS_AWAIT + url)

    def checks_overdue(self, url: str) -> bool:
        """Whether the pending head of `url` has been waited on past `CI_BOUND_S`."""
        held = self._awaiting.get(url)
        return held is not None and self._wall() >= held[1]

    def _stop_judging(self, url: str) -> None:
        if (held := self._judging.pop(url, None)) is not None:
            self._cancel(JUDGE_AWAIT + url)
            if (settled := self._settled.get(url)) and settled[0] == held[0] and settled[1] is None:
                self._settled[url] = (held[0], None, 0.0)  # no wait runs for the answer now: a reopen reads it

    def _checks_lapsed(self, url: str) -> bool:
        record = pull_record(self._store, url)
        if record and self._checks and self._unsettled(record):  # else the end event arrived
            self._missed("checks", f"the checks of {url}")
            heads, held = self._checked.get(url, (None, None))
            if heads != self._heads(record) or held is not None:  # no read of these heads is in flight
                self._read_checks(url, record)
        return False  # the read's own hand-in derives

    def _judge_lapsed(self, url: str) -> bool:
        held, settled = self._judging.pop(url, None), self._settled.get(url)
        if held and settled and settled[0] == held[0] and settled[1] is None:  # else the end event arrived
            self._missed("mergeable", f"the mergeability of {url}")
            self._settled[url] = (held[0], None, 0.0)
            self._read_mergeable(url, *held)
        return False

    def _read_checks(self, url: str, record: dict[str, Any]) -> None:
        self._checked[url] = self._heads(record), None
        threading.Thread(target=self._settle_checks, args=(url, record), name="task-actor-checks", daemon=True).start()

    def _settle_checks(self, url: str, record: dict[str, Any]) -> None:
        if self._checks is None:
            return
        failed = False
        try:
            self._checks(record)
        except Exception as error:  # the head stays pending, read again after `RETRY_S`
            self._failed("checks", f"the checks of {url}", error)
            failed = True

        def settle() -> None:
            if failed:
                self._checked[url] = self._heads(record), (None, self._clock() + RETRY_S)
                self._later(RETRY_S, self._hand_in, url, "checks retry")  # no PR event may follow to derive again
            elif read_back := pull_record(self._store, url):  # the head and required names the read stored
                moved = self._checks_of(read_back) != self._checks_of(record)
                if read_back["verdict"]["draft"] and moved and read_back["verdict"]["checks"] != ChecksVerdict.PASSED:
                    self._checked.pop(url, None)  # a later posted pass reads the draft again
                    return
                # the heads the read began on, so one pushed or corrected while it ran is still due
                (head, judged), (now_head, now_judged) = self._heads(record), self._heads(read_back)
                heads = head or now_head, judged or now_judged
                self._checked[url] = heads, (self._required_names(read_back), math.inf)

        self._hand_in(url, "checks read", settle)

    def _read_mergeable(self, url: str, version: Version, repo: str, number: int) -> None:
        """Read GitHub's answer on a thread of its own, so the actor's lock never waits on the network."""
        if (url, version) in self._reading:
            return
        self._reading.add((url, version))
        threading.Thread(
            target=self._settle_mergeable, args=(url, version, repo, number), name="task-actor-mergeable", daemon=True
        ).start()

    def _read_ended(self, url: str, repo: str, number: int) -> None:
        """Once per pull request, ask the forge on a thread of its own how it stands: a pull request linked after it
        opened or ended gets no delivery of that, and its record would wait on checks that never come. The forge posts
        an end it finds as its event, which stores it and derives the tasks citing it; an open one is stored over a
        record no delivery wrote. A failed read or store is tried again after `RETRY_S`."""
        if self._forge is None or url in self._ended_read:
            return
        self._ended_read.add(url)
        threading.Thread(
            target=self._settle_ended, args=(url, repo, number), name="task-actor-ended", daemon=True
        ).start()

    def _settle_ended(self, url: str, repo: str, number: int) -> bool:
        """Ask the forge whether the pull request ended, which posts the end it finds, and say whether it found one."""
        assert self._forge is not None
        asked = self._wall()
        try:
            found = self._forge.verdicts(repo, number)
        except Exception as error:
            self._failed("ended", f"whether {url} ended", error)
            if not isinstance(error, PullMissing):  # a pull request the forge does not know never ends
                self._retry_ended(url)
            return False
        if found.state == ProposalState.OPEN:
            if self._store_open(url, repo, number, found, asked):
                self._hand_in(url, "open read")
            return False
        return True

    def _store_open(self, url: str, repo: str, number: int, found: Verdicts, asked: float) -> bool:
        """Store that the pull request is open, with `found` on a record no delivery wrote; say whether that changed
        what its tasks read. Stored, so a worker a restart or reload replaced does not ask about every one again."""
        moved = False

        assert (state := self._state) is not None  # only `record` asks the forge, and only with its state

        def change(current: dict[str, Any] | None) -> dict[str, Any] | None:
            nonlocal moved
            stored, moved = state.read_open(current, repo, number, found, asked)
            return stored

        try:
            return self._store.amend(repo, number, change) and moved
        except Exception:
            logger.exception("task actor: cannot store that %s#%s is open", repo, number)
            self._retry_ended(url)
            return False

    def _retry_ended(self, url: str) -> None:
        # no PR event may follow to derive again, so the retry derives on its own
        self._later(RETRY_S, self._hand_in, url, "ended retry", lambda: self._ended_read.discard(url))

    def _settle_mergeable(self, url: str, version: Version, repo: str, number: int) -> None:
        try:
            answer = self._mergeable(repo, number)
        except (
            Exception
        ) as error:  # a read that fails leaves the stored answer to stand, as a read that says nothing does
            self._failed("mergeable", f"whether {url} merges", error)
            answer = None
        if answer in JUDGED and version[0] and not self._store_mergeable(url, repo, number, version, answer):
            answer = None
        if answer == ENDED and self._forge is not None and not self._settle_ended(url, repo, number):
            answer = None  # the end is unstored: asked again as an unanswered read is

        def settle() -> None:
            self._reading.discard((url, version))
            again = math.inf
            if answer in JUDGED:
                self._unanswered.pop((url, version), None)
            elif answer != ENDED:
                self._unanswered[url, version] += 1
                if (tried := self._unanswered[url, version]) <= MERGEABLE_RETRIES:
                    # no PR event may follow to derive again, so the retry derives on its own
                    delay = RETRY_S * 2 ** (tried - 1)
                    again = self._clock() + delay
                    self._later(delay, self._hand_in, url, "mergeable retry")
                else:
                    logger.warning("task actor: %s still unanswered after %d reads; a push reads it", url, tried)
            self._settled[url] = (version, answer, again)

        self._hand_in(url, "mergeable read", settle)

    def _read_head(self, url: str, version: Version, repo: str, number: int) -> None:
        """Read GitHub's head for the pull request on a thread of its own."""
        if (url, version) in self._reading:
            return
        self._reading.add((url, version))
        threading.Thread(
            target=self._settle_head, args=(url, version, repo, number), name="task-actor-head", daemon=True
        ).start()

    def _settle_head(self, url: str, version: Version, repo: str, number: int) -> None:
        moved = self._head_moved(url, repo, number, version[0])

        def settle() -> None:
            if moved is None:  # unread: the conflict stays unconfirmed, and no read starts again until the retry
                self._later(RETRY_S, self._hand_in, url, "head retry", lambda: self._reading.discard((url, version)))
                return
            self._reading.discard((url, version))
            if not moved:  # a moved head's new version is judged on the derive that follows
                self._head_read.add((url, version))

        self._hand_in(url, "head read", settle)

    def _head_moved(self, url: str, repo: str, number: int, head: str) -> bool | None:
        """Whether GitHub's head for the pull request is not `head`, which it then stores: a push whose delivery never
        arrived left the record on `head`, and the verdicts it held, behind. None when the read fails or says nothing."""
        if self._live_head is None:
            return None
        try:
            live = self._live_head(repo, number)
        except Exception as error:
            self._failed("head", f"the head of {url}", error)
            return None
        if not live or not head:
            return None
        if live == head:
            return False

        assert (state := self._state) is not None  # only `record` reads a head, and only with its state

        def change(current: dict[str, Any] | None) -> dict[str, Any] | None:
            if current is None or current["state"] != "OPEN" or state.version(current)[0] != head:
                return None
            return current | state.moved_head(current, live, self._clock())

        try:
            self._store.amend(repo, number, change)
        except Exception:
            logger.exception("task actor: cannot store the new head of %s#%s", repo, number)
        return True

    def _store_mergeable(self, url: str, repo: str, number: int, version: Version, answer: str) -> bool:
        # GitHub sends no event when a base push turns a pull request conflicting, so the answer is the store's only update;
        # a record whose head or base tip moved since the read keeps its value for the next read to settle
        assert (state := self._state) is not None  # only `record` reads mergeability, and only with its state

        def change(current: dict[str, Any] | None) -> dict[str, Any] | None:
            if current is None or current["state"] != "OPEN":
                return None
            return state.store_answer(current, version, answer)

        try:
            (record,) = self._store.find(repo, number, detailed=True) or [None]
            if record and record["state"] == "OPEN" and state.version(record)[0] == version[0]:
                self._heard(record, answer, version[1] or "")
                self._posted[url] = version, record["verdict"]["head"]  # stored next: not posted a second time
        except Exception:  # the record keeps the old answer, so the read is asked again as an unanswered one is
            logger.exception("task actor: cannot post whether %s#%s merges", repo, number)
            return False
        try:
            self._store.amend(repo, number, change)
        except Exception:  # the in-memory answer still stands; the next version's read stores again
            logger.exception("task actor: cannot store whether %s#%s merges", repo, number)
        return True
