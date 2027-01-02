"""Follows the log to keep each session's subscription on the task it holds.

Any move of a task, and any claim that lands (which writes no lane entry when the task is already in the working lane,
such as a new session adopting it, and names that session as the holder; a refused claim changes nothing), re-reads its holder from the board: every session that took subjects from the task and no longer holds
it drops them, and the holder gets the subjects its task kind's `claim` rule names, with the `pr_opened` subjects of
each pull request the task already cites. A pull request opening adds its `pr_opened` subjects to the holder, and a session dispatched to a task no other session holds, or replacing the one that does, gets the `claim` subjects, since a dispatch to a task already in the working lane writes no lane entry (a lane move drops them if the dispatch is refused). A holder also holds `incident.global.>`, and `incident.<topic>.>` for each topic its kind's rules name, dropped with the task's other subjects. A kind with no rules, or a rule with no subject, subscribes the session to nothing else.
Both are idempotent, so the bridge replaying an entry after a restart changes nothing. A task in a finished lane has no
holder though its file keeps the assignee, so its move to one drops the session's subjects; `reconcile` does the same for
every task a session's subscription holds and the session no longer does, such as those an older release left (a task
the read model does not return, or shows open with no holder, is skipped, never read as unheld: a restart's read model may not have folded the claim, and a move drops a released holder), and grants
each holder the `claim` subjects now named, so a claim list that grew reaches a session that claimed before. The entry's own lane says the task finished: the
read model the holder is read from is projected on another tail and may not have folded the move yet, so a move into
an open lane the read model's row does not show yet drops no session: a lagging row would read the holder as gone. After each
lane move and each `reconcile`, `settle` takes the names of the sessions that still have a consumer, so the
registrations of the sessions that ended, and those an older release left, are removed, and with them the consumers
nothing can deliver to. Settling asks machines which sessions run, so `background` runs it off the publishing path:
it takes the ask and answers what requests one run, by default running it in the request. A session whose subscription
changed while it was asked after is settled again. A session's explicit subscriptions go once it has ended and the task it was bound to is
finished, whichever comes last: at its `SESSION_ENDED`, at the task's finishing move, or at a `reconcile`. A session
bound to no task, or one that holds an open task, keeps them.

A `session-line` entry subscribes its session to its own line subject (`expects`), ahead of the publish.
"""

import threading
from collections.abc import Callable, Collection, Mapping
from typing import Any, Protocol

from starpulse.bridge.following.delivery import session_event
from starpulse.bridge.subjects.naming import (
    CLAIMS,
    GLOBAL_INCIDENTS,
    INCIDENT,
    LANES,
    MACHINE,
    line_subject,
    pull_number,
    pull_of,
    token,
)
from starpulse.bridge.subjects.subscriptions import EXPLICIT, Rules, Subscription, covers, expand
from starpulse.event_log.log.event_log import Entry
from starpulse.event_log.sessions import lines as session_lines

#: Takes the sessions with a consumer; answers those whose registration it just removed and those no registration
#: reaches and no process runs.
Removing = Callable[[str, Callable[[bool], bool]], bool]
Settle = Callable[[Collection[str], Removing], tuple[Collection[str], Collection[str]]]

__all__ = ["Subscriber"]

OPENED = "PR_OPENED"

DISPATCHED = "SESSION_DISPATCHED"

ENDED = "SESSION_ENDED"

#: The origin an older bridge stored every registered session's `global` subscription under.
_STORED_DEFAULT = "default"


class Store(Protocol):
    def get(self, session: str) -> Subscription: ...

    def put(self, session: str, subscription: Subscription) -> None: ...

    def holding(self, origin: str) -> list[str]: ...

    def sessions(self) -> dict[str, Subscription]: ...


def _named_events(subscription: Subscription) -> frozenset[str]:
    return frozenset(
        subject for subjects in subscription.origins.values() for subject in subjects if session_event(subject)
    )


class Subscriber:
    def __init__(
        self,
        board: str,
        rules: Mapping[str, Rules],
        store: Store,
        feed: Callable[[], Any],
        settle: Settle | None = None,
        running: Callable[[str], bool] | None = None,
        bound: Callable[[str], str | None] | None = None,
        switched: Callable[[str], bool] = lambda session: False,
        background: Callable[[Callable[[], None]], Callable[[], None]] = lambda work: work,
    ) -> None:
        self._board, self._rules, self._store, self._feed = board, rules, store, feed
        self._switched = switched
        self._running = running
        self._bound = bound
        self._settle = settle
        self._lock = threading.Lock()
        #: The session events each session's subscription names, by session: replaced whole, never changed in place, so
        #: `asks` reads it with no lock.
        self._named: dict[str, frozenset[str]] = {}
        #: Whether a settle is owed, and the tasks moves finished since the last one.
        self._due, self._finished = False, set[str]()
        #: The sessions given a consumer since the settle now running read their names.
        self._given: set[str] = set()
        self._request = background(self._settle_due)

    def handle(self, entry: Entry) -> None:
        with self._lock:
            self._follow(entry)
            due = self._due
        if due:
            self._request()

    def _follow(self, entry: Entry) -> None:
        ended = (
            token((entry.fields.get("data") or {}).get("session") or "") if entry.fields.get("event") == ENDED else ""
        )
        if entry.stream == MACHINE and ended:  # an end may name no session
            self._end(ended)
        task = str(entry.fields.get("task") or "")
        if not task:
            return
        if entry.stream == CLAIMS and not entry.fields.get("session"):
            return  # a refused claim moves no holder
        if entry.stream in (LANES, CLAIMS):
            # a lane move's session is its writer, often the holder's local id rather than the assignee's URL
            claimant = str(entry.fields.get("session") or "") if entry.stream == CLAIMS else ""
            lane = str(entry.fields.get("lane") or "")
            self._moved(task, lane, claimant)
            self._owe({task} if self._feed().roles.finished(lane) else set())
        elif entry.stream == MACHINE and entry.fields.get("event") == OPENED and (number := pull_number(entry)):
            holder, rules, _ = self._holder(self._feed().task(task, lean=True))
            self._grant(holder, task, expand(self._board, rules.pr_opened, task=self.uuid_of(task), pr=number))
        elif entry.stream == MACHINE and entry.fields.get("event") == DISPATCHED:
            data = entry.fields.get("data") or {}
            self._unsubscribe_switched(data.get("replaces") or "")
            self._dispatched(task, token(data.get("session") or ""), token(data.get("replaces") or ""))

    def expects(self, entry: Entry) -> None:
        """Subscribe the session of a `session-line` entry to its line's subject before the line is published: a consumer
        made after it is not handed it. Any holder's line waits this way, whether or not a dispatch named the session."""
        if entry.stream != MACHINE or entry.fields.get("machine") != session_lines.MACHINE:
            return
        session = token(str(entry.fields.get("run") or ""))
        if subject := line_subject(self._board, session):
            with self._lock:
                self._grant(session, session_lines.MACHINE, [subject])

    def asks(self, subject: str) -> bool:
        """Whether a message on `subject` is worth publishing: a task's session event is, only when a session's subscription
        names it. A wildcard such as `task.<id>.>` covers one but delivery acks it with no line, so publishing it only
        wakes a pass over the consumers."""
        return not session_event(subject) or any(
            covers(held, subject) for named in self._named.values() for held in named
        )

    def _put(self, session: str, subscription: Subscription) -> None:
        self._store.put(session, subscription)
        if subscription.filters:
            self._given.add(session)
        self._named = {**self._named, session: _named_events(subscription)}

    def uuid_of(self, key: str) -> str:
        """The stored UUID the board holds for the task `key` names, else `key`: the token its subjects carry."""
        return self._feed().uuid_of(key) or key

    def change(self, session: str, subjects: list[str], add: bool) -> tuple[bool, list[str]]:
        """Add the explicit `subjects` to `session`'s subscription, or remove them; whether it changed, and its filters.
        A subject of a task named by its key (`task.<key>.>`) is the one of its UUID, the token its events publish on."""
        subjects = [self._by_uuid(subject) for subject in subjects]
        with self._lock:
            subscription = self._store.get(session)
            if add:
                changed = subscription.add(EXPLICIT, subjects)
            else:
                changed = any([subscription.remove(subject) for subject in subjects])
            if changed:
                self._put(session, subscription)
            return changed, subscription.filters

    def _end(self, session: str) -> None:
        """Drop the explicit subscriptions of the ended `session` when the task it held is finished."""
        subscription = self._store.get(session)
        if EXPLICIT in subscription.origins and self._outlived(session, subscription):
            subscription.drop(EXPLICIT)
            self._put(session, subscription)

    def _outlived(self, session: str, subscription: Subscription, finished: Collection[str] = ()) -> bool:
        """Whether the task `session` was bound to is finished, `finished` holding any the read model may not show so yet,
        and it holds no open task's subjects: an ended session's explicit subscriptions would then only restart it."""
        if not self._bound or not (task := self._bound(session)):
            return False
        feed = self._feed()
        moved = any(self.uuid_of(task) == self.uuid_of(other) for other in finished)
        done = moved or feed.is_done(task) or feed.is_archived(task)
        return bool(done) and not self._holds_open(subscription)

    def _by_uuid(self, subject: str) -> str:
        head, found, rest = subject.partition(f"starpulse.{self._board}.task.")
        key, dot, tail = rest.partition(".")
        return f"{head}{found}{self.uuid_of(key)}{dot}{tail}" if found and key not in ("*", ">") else subject

    def _holder(self, agent: dict[str, Any] | None) -> tuple[str, Rules, list[str]]:
        """The session holding the task the read model's row `agent` shows (empty when there is no open row or it has no
        holder), its kind's rules (else the `default` table's), and the subjects of the `global` incident topic and of
        those the rules name."""
        if not agent or self._feed().roles.finished(agent.get("state")):
            return "", Rules(), []
        rules = self._rules.get(agent.get("kind") or "", self._rules.get("default", Rules()))
        topics = [GLOBAL_INCIDENTS, *(f"{INCIDENT}{topic}.>" for topic in rules.topics)]
        return token(agent.get("assignee") or ""), rules, topics

    def reconcile(self) -> None:
        """Drop each task's subjects from every session that does not hold the task now (an open task showing no holder is left, as the claim may not be folded), and give each holder the
        `claim` subjects its kind names now, so a claim list that grew since the session claimed reaches it; a holder
        whose task only another session held gets them too. An explicit subject a session stored by task key, before events published
        on the UUID, is rewritten to the UUID form."""
        with self._lock:
            sessions = self._store.sessions()
            self._named = {session: _named_events(subscription) for session, subscription in sessions.items()}
            unheld: dict[str, tuple[str, list[str], list[str]]] = {}
            for session, subscription in sessions.items():
                explicit = subscription.origins.get(EXPLICIT, set())
                by_uuid = {
                    self._by_uuid(subject) for subject in explicit
                }  # one stored before UUID publishing names a key
                changed = by_uuid != explicit
                if changed:
                    subscription.origins[EXPLICIT] = by_uuid
                changed |= subscription.drop(_STORED_DEFAULT)
                for origin in [origin for origin in subscription.origins if origin != EXPLICIT]:
                    if (row := self._feed().task(origin, lean=True)) is None:
                        continue
                    holder, rules, incidents = self._holder(row)
                    if not holder and not self._feed().roles.finished(row.get("state")):
                        continue  # may not have folded the claim: a move drops it, never a restart
                    if holder != session:
                        if (
                            holder
                            and origin not in unheld
                            and origin not in sessions.get(holder, Subscription()).origins
                        ):
                            unheld[origin] = (holder, self._held(origin, rules), incidents)
                        changed |= subscription.drop(origin)
                    else:
                        changed |= subscription.add(origin, self._held(origin, rules))
                        changed |= subscription.replace_prefixed(origin, INCIDENT, incidents)
                if changed:
                    self._put(session, subscription)
            for origin, (holder, subjects, incidents) in unheld.items():
                self._grant(holder, origin, subjects, incidents)
            self._owe(set())
        self._request()

    def _owe(self, finished: set[str]) -> None:
        if self._settle or self._bound:
            self._due = True
            self._finished |= finished

    def _settle_due(self) -> None:
        """Delete the consumer of each session whose registration was just removed, and of each no registration reaches
        that holds no open task's subjects: one dispatched and not yet registered holds them. Then drop the explicit
        subscriptions of each session not running whose task is finished. Machines are asked with the lock released."""
        with self._lock:
            if not self._due:
                return
            finished, self._finished, self._due = self._finished, set[str](), False
            sessions, self._given = self._store.sessions(), set[str]()
        try:
            changed = False
            _removed, unreachable = self._settle(sessions, self._removing) if self._settle else ((), ())
            for session in unreachable:
                if session in sessions:
                    changed |= self._apply(session, sessions[session], self._drop_unreachable)
            running = self._running
            for session, asked in sessions.items():
                if (
                    running
                    and EXPLICIT in asked.origins
                    and self._outlived(session, asked, finished)  # asked first: `running` calls its machine
                    and not running(session)
                ):
                    changed |= self._apply(session, asked, self._drop_explicit)
        except Exception:
            with self._lock:
                self._owe(finished)  # the next request settles it
            raise
        if changed:
            with self._lock:
                self._owe(finished)
            self._request()

    def _removing(self, session: str, delete: Callable[[bool], bool]) -> bool:
        """Remove `session`'s registration by `delete`, told whether a consumer was given since the names `settle` has
        were read, and with it the consumer, so neither is judged by what the other was before."""
        with self._lock:
            if not delete(session in self._given):
                return False
            if self._store.get(session).origins:  # a consumer with no subscription is not a session's
                self._put(session, Subscription())
            return True

    def _apply(self, session: str, asked: Subscription, drop: Callable[[str, Subscription], None]) -> bool:
        """Run `drop` on `session`'s subscription while it is the one `asked` about; whether it is another now, so that
        it is to be settled again."""
        with self._lock:
            subscription = self._store.get(session)
            if not subscription.origins:
                return False
            if subscription.origins != asked.origins:
                return True
            drop(session, subscription)
            return False

    def _drop_unreachable(self, session: str, subscription: Subscription) -> None:
        if not self._holds_open(subscription):
            self._put(session, Subscription())

    def _drop_explicit(self, session: str, subscription: Subscription) -> None:
        subscription.drop(EXPLICIT)
        self._put(session, subscription)

    def _holds_open(self, subscription: Subscription) -> bool:
        rows = (self._feed().task(o, lean=True) for o in subscription.origins if o != EXPLICIT)
        return any(row and not self._feed().roles.finished(row.get("state")) for row in rows)

    def _moved(self, task: str, lane: str, claimant: str) -> None:
        """`claimant` is a landed claim's session: the holder, though the read model may not have folded the claim. A
        lane move whose lane the read model's open row does not show yet drops no session, so a lagging row never
        drops the holder."""
        row = None if self._feed().roles.finished(lane) else self._feed().task(task, lean=True)
        holder, rules, incidents = self._holder(row)
        holder = token(claimant) if claimant else holder
        state = str((row or {}).get("state") or "")
        behind = (
            bool(lane)
            and not self._feed().roles.finished(lane)
            and (row is None or bool(state) and state != self._feed().roles.keyed(lane))
        )
        held = [] if behind else self._store.holding(task)
        dropping = [session for session in held if session != holder]
        for session in dropping:
            subscription = self._store.get(session)
            subscription.drop(task)
            self._put(session, subscription)
        self._grant(holder, task, self._held(task, rules) if holder else [], incidents)

    def _unsubscribe_switched(self, session: str) -> None:
        """Drop every subscription, its own included, of a `session` its task was switched from to another account:
        nothing that arrives for them may wake it."""
        if session and self._switched(session):
            self._put(token(session), Subscription())

    def _dispatched(self, task: str, session: str, replaces: str) -> None:
        """A session dispatched to a task adopts it, and one already in the working lane, as at the scheduler's start, gets no
        lane entry, so this is the only entry that reaches its holder. The read model's lane may lag, so the lane is not
        checked: a refused dispatch leaves a task out of the working lane, and its next move drops the session. One
        another session holds is left to that session, unless the dispatch `replaces` it: that holder was found dead, and
        the read model may still show it, with no entry following a rebind."""
        holder, rules, incidents = self._holder(self._feed().task(task, lean=True))
        if session and holder in ("", session, replaces):
            # A lagging row names no topic: only a move drops what the session holds.
            self._grant(session, task, self._held(task, rules) + incidents, incidents if rules.topics else None)

    def _held(self, task: str, rules: Rules) -> list[str]:
        """The `claim` subjects, with the `pr_opened` subjects of each pull request the task already cites: a session
        claiming after the PR opened, or claiming again from Waiting, never saw its `PR_OPENED`."""
        subjects = expand(self._board, rules.claim, task=self.uuid_of(task))
        if rules.pr_opened:
            for pr in filter(None, map(pull_of, self._feed().cited(task))):
                subjects += expand(self._board, rules.pr_opened, task=self.uuid_of(task), pr=pr)
        return subjects

    def _grant(self, session: str, task: str, subjects: list[str], incidents: list[str] | None = None) -> None:
        """Add `subjects` to the session's subscription under `task`; with `incidents`, they are also the only incident
        subjects it holds there, so a topic dropped from its kind's rules stops reaching it."""
        if not session:
            return
        subscription = self._store.get(session)
        changed = subscription.add(task, subjects)
        if incidents is not None:
            changed |= subscription.replace_prefixed(task, INCIDENT, incidents)
        if changed:
            self._put(session, subscription)
