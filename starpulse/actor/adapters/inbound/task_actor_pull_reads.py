"""The pull requests behind a task: their reads, links and merges, and the work and awaits they answer."""

from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from starpulse.actor.adapters.inbound.task_actor_shared import _ONE_TRY, BOARD, HOLDER_RESUME, _run_left, logger
from starpulse.actor.model import derivation
from starpulse.actor.model.derivation import TERMINAL
from starpulse.board.adapters.holder_idle import HARNESS_MACHINE
from starpulse.history.adapters.outbound import sieve
from starpulse.pulls.adapters.outbound.pull_requests import PULL_URL
from starpulse.pulls.model.verdict import verdict_of
from starpulse.pulls.ports.forge import ForgeReads

if TYPE_CHECKING:  # annotation only
    from starpulse.actor.adapters.inbound.task_actor import TaskActor
    from starpulse.pulls.adapters.outbound.pulls import PullStore

#: The deliver states after its pull request opened.
_DELIVERED = frozenset({"pr_opened", "ci_green", "pr_ready"})


def _run_ended(delivery: Mapping[str, Any]) -> bool:
    # a run links its pull request as it opens it: a link still missing after its `DELIVER_FINISHED` was refused or went unconfirmed
    trail = delivery.get("trail") or ()
    return bool(trail) and trail[-1]["event"] == "DELIVER_FINISHED"


class PullReadsMixin:
    def _init_pull_reads(
        self,
        store: PullStore,
        awaits: Sequence[str],
        owner_source: str,
        forge: ForgeReads | None,
    ) -> None:
        #: The forge's verdicts on a pull request now, asked once before an idle settle parks a task on one the store still
        #: holds open.
        self._forge = forge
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
                    self.touch(self._webhooks(self._read_pulls(), "merge webhook"), observed)
            except Exception:
                logger.exception("task actor: cannot derive the tasks of a merge webhook")

    def _derive_main_readers(self: TaskActor) -> None:
        """Re-derive every open task whose checks read main's health (`_reads_main`), on the caller's thread. A failure is
        logged, never raised to the consumer."""
        observed = self._clock()
        try:
            with self._pressing(), self._lock:
                names = [name for name in self._open.seen if self._reads_main(name)]
                self._unsettle(names)  # main's health is no fact a digest holds
                self.touch(self._webhooks(names, "main checks run"), observed)
        except Exception:
            logger.exception("task actor: cannot derive the tasks that read main's health")

    def _reads_main(self: TaskActor, name: str) -> bool:
        """Whether the task owns a failure or waits on a task that does: the two checks that read main's health."""
        return self._owns_failure(name) or any(map(self._owns_failure, self._open.seen[name][1]))

    def _pulls_unread(self: TaskActor) -> bool:
        return any(self._open.pull_states.get(url) != self._pull_state(url) for url in tuple(self._open.by_pr))

    def _read_pulls(self: TaskActor) -> set[str]:
        """The tasks linking a pull request whose state changed since it was last read."""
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
                    self.touch(self._webhooks(sorted(self._open.by_pr.get(url, ())), why))
        except Exception:  # touch derives under the lock and may raise
            logger.exception("task actor: cannot derive the tasks of %s on its %s", url, why)

    def _own_prs(self: TaskActor, agent: dict[str, Any]) -> list[str]:
        return agent["delivered"]

    def _ended_unproved(self: TaskActor, agent: dict[str, Any]) -> bool | None:
        # None while an own pull request is open or unread; else whether no lifecycle rule takes the task:
        # none proves the work since its work floor and every merge has a time, or superseded closed pull requests
        # raise no ask and nothing closes it
        records = [self._record(url) for url in self._own_prs(agent)]
        if not records or not all(record and record["state"] in TERMINAL for record in records):
            return None
        if derivation.pr_terminal(self._port, agent) is None:
            return all(record["mergedAt"] or record["state"] != "MERGED" for record in records if record)
        return (
            derivation.closed_unmerged(self._port, agent) is not None
            and derivation.pr_closed_unmerged(self._port, agent) is None
            and derivation.pr_closed_unmerged_complete(self._port, agent) is None
        )

    def _pull_state(self: TaskActor, url: str) -> tuple[str, str | None, bool, str, str, str, str, int, bool]:
        record = self._record(url)
        if record is None:
            return "", None, False, "", "", "", "", 0, False
        verdict = verdict_of(record)
        return (
            record["state"],
            record["mergeSha"],
            record["isDraft"],
            verdict["head"],
            verdict["conflict"],
            verdict["checks"],
            record.get("updatedAt") or "",
            record["threads"],
            verdict["settled"],
        )

    def _heads(self: TaskActor, agent: dict[str, Any]) -> dict[str, str]:
        """The head of each own pull request of the task the store holds."""
        records = {url: self._record(url) for url in self._own_prs(agent)}
        return {url: verdict_of(record)["head"] for url, record in records.items() if record}

    def _merged_on_forge(self: TaskActor, name: str) -> bool:
        """Before the settle that would park `name`, ask the forge whether a ready pull request of its own merged, as
        GitHub can first send the `closed` delivery minutes after the merge, and say whether one did. The forge posts the
        merge as its event, whose projection derives the task, so the settle parks nothing. A failed read says nothing."""
        with self._lock:
            agent = self._feed.task(name, lean=True)
            if self._forge is None or not agent:
                return False
            _, count = self._memory.resumes(name, self._nudge_key(agent))
            if count < _ONE_TRY:
                return False
            records = [self._record(url) for url in self._own_prs(agent)]
        merged = False
        for record in records:
            if not record or record["state"] != "OPEN" or record["isDraft"]:
                continue
            repo, number = record["repo"], record["number"]
            try:
                merged |= self._forge.verdicts(repo, number).state == "merged"
            except Exception as error:
                logger.warning("task actor: cannot read whether %s#%s merged: %s", repo, number, error)
        return merged

    def _progress(self: TaskActor, agent: dict[str, Any]) -> tuple[Any, ...]:
        """What a task's progress reads: each submachine placement and the time of its last step, and the head of each own
        pull request; the harness machine's session events are the settles themselves, and a `HOLDER_RESUME` is the
        resume itself, so they are none, nor is a placement it alone made."""
        name = agent["id"]
        placed = (
            (machine, each["state"], at)
            for machine in sorted(self._feed.machines)
            if machine not in (BOARD, HARNESS_MACHINE)
            and (each := self._feed.machine_task(machine, name))
            and (at := self._last_step(each)) is not None
        )
        return (*placed, *sorted(self._heads(agent).items()))

    @staticmethod
    def _last_step(placement: dict[str, Any]) -> float | None:
        return next((step["at"] for step in reversed(placement["trail"]) if step["event"] != HOLDER_RESUME), None)

    def _awaits(self: TaskActor, agent: dict[str, Any], lenses: bool = True) -> dict[str, Any] | None:
        """The event that ends the wait of a settled task, `{"event", "pr"?}` as the card draws it, None when none
        does: its open pull request's checks still pending, or a required one still running under a failing verdict (a CI pass,
        fail or merge), a pull request of its own the store holds no record of yet (the record landing), a delivery run
        not yet finished (its `DELIVER_FINISHED`), a task citing
        none whose deliver machine opened its pull request (the cite or the record landing) until the run's
        `DELIVER_FINISHED`, after which a missing link was refused and the holder is nudged to link it, or an unfinished
        placement in an awaited machine (`awaits`): a lens a link of the phase it is in runs, until its exit state (a
        placement left while the task is in no such phase holds nothing), else a machine no link names, until a final
        state. `lenses` False leaves the linked machines out: a settle asks `confirm` whether a lens runs."""
        name = agent["id"]
        own = self._own_prs(agent)
        for url in own:
            state, _, _, _, conflict, _, _, _, settled = self._pull_state(url)
            unjudged = self._unjudged(url) and not self.reads.unheard(url)  # an answer no event delivered ends no wait
            # a pending head, or a failure while a required check still runs, is a wait: its verdict is not settled
            if not state or state == "OPEN" and not settled and conflict != "conflicted" or unjudged:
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
            if not placed:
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
            elif not any(
                each["id"] == placed["state"] and each["final"]
                for each in self._feed.machines.get(machine, {}).get("states", ())
            ):
                return {"event": f"{machine} machine"}
        return None

    def _unjudged(self: TaskActor, url: str) -> bool:
        """Whether the pull request is ready and green with no verdict yet on whether it merges."""
        state, _, draft, _, conflict, checks, *_ = self._pull_state(url)
        return state == "OPEN" and not draft and checks == "passed" and conflict == "unknown"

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
