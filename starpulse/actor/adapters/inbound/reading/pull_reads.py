"""The pull requests behind a task: their reads, links and merges, and the work and awaits they answer."""

from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from starpulse.actor.adapters.inbound.shared import BOARD, HOLDER_RESUME, _run_left, logger
from starpulse.actor.model import derivation
from starpulse.actor.model import met as criteria
from starpulse.actor.model.derivation import TERMINAL
from starpulse.board.model import holds
from starpulse.contracts.values.pull_values import ChecksVerdict, Conflict
from starpulse.contracts.values.state_values import MachineState
from starpulse.event_log.metrics import sieve
from starpulse.history.model.liveness import HARNESS
from starpulse.pulls.ports.stored_pulls import PULL_URL, FollowedPulls, landed

if TYPE_CHECKING:  # annotation only
    from starpulse.actor.adapters.inbound.task_actor import TaskActor

#: The deliver states after its pull request opened.
_DELIVERED = frozenset({MachineState.PR_OPENED, MachineState.PR_READY})


def _run_ended(delivery: Mapping[str, Any]) -> bool:
    # a run links its pull request as it opens it: a link still missing after its `DELIVER_FINISHED` was refused or went unconfirmed
    trail = delivery.get("trail") or ()
    return bool(trail) and trail[-1]["event"] == "DELIVER_FINISHED"


class PullReadsMixin:
    def _init_pull_reads(
        self,
        store: FollowedPulls,
        awaits: Sequence[str],
        owner_source: str,
    ) -> None:
        self._owner_source = owner_source
        #: The machines whose unfinished placement of a task holds its settled session (`awaits`).
        self._awaiting = tuple(awaits)

    def _merge_after_entry(self: TaskActor, agent: dict[str, Any], merged: float | None) -> bool:
        # a merge before a parked task's entry waited on the operator, and one before a reopen is no new delivery: a
        # reopened task back in Review closes on its earlier merge as soon as it enters
        roles = self._feed.roles
        floors = {
            roles.working: derivation.work_floor(self._port, agent),
            roles.attention: derivation.entered(agent),
            roles.review: derivation.entered(agent),
        }
        return merged is not None and merged >= floors.get(agent["state"], 0.0)

    def pulls_changed(self: TaskActor) -> None:
        """Re-derive the tasks whose pull requests read differently since the last call; the server calls it after each
        projection of the pull request store."""
        observed = self._clock()
        if self._store.rev == self._open.store_rev and not self._pulls_unread():  # no lock: nothing a task cites moved
            sieve.count("pulls", "unchanged", sieve.DROPPED)
            return
        sieve.count("pulls", "unchanged", sieve.KEPT)
        with self._pressing(), self._lock:
            touched = self._read_pulls()
            if self._store.rev != self._open.store_rev:  # a pin bump is no pull request any task cites
                self._open.store_rev = self._store.rev
                touched |= self._holding("pin_held")
            self._end_on_pulls(touched)
            self.touch(self._webhooks(touched, "pull requests projected"), observed)

    def merge_received(self: TaskActor, received_at: float) -> None:
        """Re-derive the tasks whose pull requests changed, on the caller's thread: the merge webhook received at
        `received_at` (wall time) moves its task without waiting on the save's entry, a projection or older deliveries,
        any of which may still land the move first. A failure is logged, never raised to the consumer."""
        observed = self._clock()
        with self._pressure.merging():
            try:
                with self._pressing(), self._lock:
                    self.metrics.merge_lock_wait.observe(self._clock() - observed)
                    self.metrics.merge_receipt_lock.observe(max(0.0, self._wall() - received_at))
                    touched = self._read_pulls()
                    self._end_on_pulls(touched)
                    moved = self.touch(self._webhooks(touched, "merge webhook"), observed)
                    # a merge in the working lane closes in two moves, and the second's record change is kept out of
                    # the catch-up after a reload, so it is derived here
                    self.touch(self._webhooks(moved, "merge webhook"), observed)
            except Exception:
                logger.exception("task actor: cannot derive the tasks of a merge webhook")

    def _derive_main_readers(self: TaskActor) -> None:
        """Re-derive every open task whose checks read main's health (`_main_readers`), on the caller's thread. A failure
        is logged, never raised to the consumer. Which tasks those are is read before the lock, so no merge webhook waits
        on it; a task indexed meanwhile derives on the new health by itself."""
        observed = self._clock()
        try:
            readers = self._main_readers()
            with self._pressing(), self._lock:
                names = [name for name in readers if name in self._open.seen]
                self._unsettle(names)  # main's health is no fact a digest holds
                self.touch(self._webhooks(names, "main checks run"), observed)
        except Exception:
            logger.exception("task actor: cannot derive the tasks that read main's health")

    def _main_readers(self: TaskActor) -> list[str]:
        """The open tasks that own a failure or wait on a task that does: the two checks that read main's health, the
        owners read together."""
        if not (self._owner_source and self.reads.watches_main):
            return []
        seen = dict(self._open.seen)  # a copy: the lock is not held here
        named = {*seen, *(each for view in seen.values() for each in view[1])}
        owners = self._feed.filed_under(self._owner_source, named)
        return [name for name, view in seen.items() if name in owners or not owners.isdisjoint(view[1])]

    def _pulls_unread(self: TaskActor) -> bool:
        return any(self._open.pull_states.get(url) != self._pull_state(url) for url in tuple(self._open.by_pr))

    def _read_pulls(self: TaskActor) -> set[str]:
        """The tasks linking a pull request whose state changed since it was last read, a merged one whose branch
        another pull request has since carried to `main` among them."""
        touched: set[str] = set()
        for url, names in tuple(self._open.by_pr.items()):
            if self._open.pull_states.get(url) != (state := self._pull_state(url)):
                self._open.pull_states[url] = state
                touched |= names
        return touched

    def _record(self: TaskActor, url: str) -> dict[str, Any] | None:
        return self.reads.record(url)

    def _read_later(self: TaskActor, delay: float, fn: Callable[..., None], *args: Any) -> None:
        """Run `fn(*args)`, a retry of the pull request read `args` name (its `url` and `why`), once `delay` seconds pass."""
        self._owe(args[0], args[1], lambda: fn(*args), delay)

    def _hand_in(self: TaskActor, url: str, why: str, settle: Callable[[], bool | None] = lambda: None) -> None:
        """Run `settle` and derive the tasks citing `url` once a read made off the lock has its answer, unless `settle`
        says the answer changed nothing."""
        try:
            with self._pressing(), self._lock:
                if self._hooks.ended:  # a move made after the notices close would miss its hook
                    return
                if settle() is False:
                    return
                self.metrics.pull_revision += 1
                self._open.pull_states[url] = self._pull_state(url)
                if not self._hooks.ended:  # a move made after the notices close would miss its hook
                    citing = sorted(self._open.by_pr.get(url, ()))
                    self._end_on_pulls(citing)
                    self.touch(self._webhooks(citing, why))
        except Exception:  # touch derives under the lock and may raise
            logger.exception("task actor: cannot derive the tasks of %s on its %s", url, why)

    def _own_prs(self: TaskActor, agent: dict[str, Any]) -> list[str]:
        # a cited pull request is the task's work only once its merge is all that is left
        if agent["delivered"] or not agent["prs"] or derivation.owed(self._port, agent):
            return agent["delivered"]
        return self._feed.work_pulls(agent["id"], self._awaits_merge(agent))

    def _merge_hold(self: TaskActor, agent: Mapping[str, Any]) -> str | None:
        """The name of the merge hold that keeps `agent` from done until its work merges, None when none does."""
        watched = getattr(self._watches, "holds", ())
        return holds.holding(watched, agent, lambda: self._feed.stored_row(agent["id"]) or {})

    def _awaits_merge(self: TaskActor, agent: Mapping[str, Any]) -> bool:
        return self._merge_hold(agent) is not None

    def _unmerged_work(self: TaskActor, agent: dict[str, Any]) -> Mapping[str, dict[str, Any] | None] | None:
        """The pull requests of `agent`'s work not merged onto the default branch since it last opened, each with its
        record, whatever word criterion it still owes; None where none stands for this opening."""
        if not (urls := self._feed.work_pulls(agent["id"], held=True)):
            return None
        roles, events = self._feed.roles, self._feed.task_events(agent["id"]).get("board", ())
        since = criteria.opened(events, agent["created"], (roles.done, roles.final))
        records = {url: self._record(url) for url in urls}
        return criteria.unmerged(records, since, lambda record: landed(self._store, record))

    def _work_merged(self: TaskActor, agent: dict[str, Any]) -> bool | None:
        left = self._unmerged_work(agent)
        return None if left is None else not left

    def _ended_unproved(self: TaskActor, agent: dict[str, Any]) -> bool | None:
        # None while an own pull request is open or unread; else whether no lifecycle rule takes the task: it neither
        # closes, waits on its proof, goes to Review nor asks about a closed delivery, and every merge has a time
        records = [self._record(url) for url in self._own_prs(agent)]
        if not records or not all(record and record["state"] in TERMINAL for record in records):
            return None
        if any(record["state"] == "MERGED" and not record["verdict"]["merged_at"] for record in records if record):
            return False
        return not (
            derivation.closes(self._port, agent)
            or derivation.delivery_ready(self._port, agent)
            or derivation.closed_pulls(self._port, agent)
        )

    def _pull_state(self: TaskActor, url: str) -> tuple[Any, ...]:
        record = self._record(url)
        if record is None:
            return "", None, False, "", "", "", "", 0, False, False, None
        verdict = record["verdict"]
        return (
            record["state"],
            verdict["merge_commit"] or None,
            verdict["draft"],
            verdict["head"],
            verdict["conflict"],
            verdict["checks"],
            record.get("updatedAt") or "",
            verdict["unresolved"],
            verdict["settled"],
            record["state"] == "MERGED" and landed(self._store, record),
            verdict.get("merged_by_bot"),  # named after the merge when the delivery trails it
        )

    def _heads(self: TaskActor, agent: dict[str, Any]) -> dict[str, str]:
        """The head of each own pull request of the task the store holds."""
        records = {url: self._record(url) for url in self._own_prs(agent)}
        return {url: record["verdict"]["head"] for url, record in records.items() if record}

    def _progress(self: TaskActor, agent: dict[str, Any]) -> tuple[Any, ...]:
        """What a task's progress reads: each submachine placement and the time of its last step, and the head of each own
        pull request; the harness machine's session events are the settles themselves, and a `HOLDER_RESUME` is the
        resume itself, so they are none, nor is a placement it alone made."""
        name = agent["id"]
        placed = (
            (machine, each["state"], at)
            for machine in sorted(self._feed.machines)
            if machine not in (BOARD, HARNESS)
            and (each := self._feed.machine_task(machine, name))
            and (at := self._last_step(each)) is not None
        )
        return (*placed, *sorted(self._heads(agent).items()))

    @staticmethod
    def _last_step(placement: dict[str, Any]) -> float | None:
        return next((step["at"] for step in reversed(placement["trail"]) if step["event"] != HOLDER_RESUME), None)

    def _awaits(
        self: TaskActor, agent: dict[str, Any], lenses: bool = True, bounded: bool = False
    ) -> dict[str, Any] | None:
        """The event that ends the wait of a settled task, `{"event", "pr"?}` as the card draws it, None when none
        does: its open pull request's checks still pending, or a required one still running under a failing verdict (a CI pass,
        fail or merge), a pull request of its own the store holds no record of yet (the record landing), a delivery run
        not yet finished (its `DELIVER_FINISHED`), a task citing
        none whose deliver machine opened its pull request (the cite or the record landing) until the run's
        `DELIVER_FINISHED`, after which a missing link was refused and the holder is nudged to link it, or an unfinished
        placement in an awaited machine (`awaits`): a lens a link of the phase it is in runs, until its exit or a final
        state (a placement left while the task is in no such phase holds nothing), else a machine no link names, until
        a final state. `lenses` False leaves the linked machines out: a settle asks `confirm` whether a lens runs.
        `bounded` counts no checks wait past its bound, as the silence nudge and the end of a turn read one."""
        name = agent["id"]
        own = self._own_prs(agent)
        for url in own:
            state, _, _, _, conflict, _, _, _, settled, *_ = self._pull_state(url)
            unjudged = self._unjudged(url) and not self.reads.unheard(url)  # an answer no event delivered ends no wait
            # a pending head, or a failure while a required check still runs, is a wait: its verdict is not settled
            waits = not state or state == "OPEN" and not settled and conflict != Conflict.CONFLICTED or unjudged
            if waits and not (bounded and self.reads.checks_overdue(url)):
                # no state: the pulls consumer lags the delivery; a conflicting head runs no checks; green checks with
                # mergeability still computing hold Review, whose read lands as the event, until the event is past its bound
                found = PULL_URL.fullmatch(url)
                event = "pull request record" if not state else "mergeable" if unjudged else "checks"
                return {"event": event, **({"pr": int(found[2])} if found else {})}
        opening = self._feed.delivery_phase
        delivery = self._feed.machine_task(opening, name) if opening else None
        unlinked = not own and delivery and delivery["state"] in _DELIVERED and not _run_ended(delivery)  # cite lags
        if unlinked or delivery and _run_left(delivery, self._wall()):
            return {"event": "deliver machine"}
        for machine in self._awaiting:
            placed = self._feed.machine_task(machine, name)
            states = self._feed.machines.get(machine, {}).get("states", ())
            if not placed or any(each["id"] == placed["state"] and each["final"] for each in states):
                continue
            named = [
                (parent, link) for parent, links in self._links.items() for link in links if link["machine"] == machine
            ]
            if named:
                if lenses and any(
                    (phase := self._phase(parent, name))
                    and link["state"] == phase["state"]
                    and placed["active"] >= phase.get("since", 0.0)
                    and not link["exits"].get(placed["state"])
                    for parent, link in named
                ):
                    return {"event": f"{machine} machine"}
            else:
                return {"event": f"{machine} machine"}
        return None

    def _unjudged(self: TaskActor, url: str) -> bool:
        """Whether the pull request is ready and green with no verdict yet on whether it merges."""
        state, _, draft, _, conflict, checks, *_ = self._pull_state(url)
        return state == "OPEN" and not draft and checks == ChecksVerdict.PASSED and conflict == Conflict.UNKNOWN

    def _dead_wait(self: TaskActor, agent: dict[str, Any]) -> str:
        """What the holder is told of an own pull request whose mergeability no event will deliver, "" with none."""
        for url in self._own_prs(agent):
            if self._unjudged(url) and (answer := self.reads.unheard(url)):
                return (
                    f"GitHub answered {answer} for {url} but the board's verdict still reads unknown, so no event "
                    "ends that wait; if the board is at fault, open or join its incident with board_incident"
                )
        return ""

    def _judged_on(self: TaskActor, name: str) -> str:
        """Each own pull request of `name`, with the head and checks verdict the store holds."""
        agent = self._feed.task(name, lean=True)
        states = {url: self._pull_state(url) for url in self._own_prs(agent)} if agent else {}
        return ", ".join(f"{url} at {state[3][:12]} checks {state[5]}" for url, state in states.items())

    def _owns_failure(self: TaskActor, task_id: str) -> bool:
        if not (self._owner_source and self.reads.watches_main):
            return False
        return str((self._read(task_id) or {}).get("source") or "").startswith(self._owner_source)
