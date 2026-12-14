"""The pull requests behind a task: their reads, links and merges, and the work and awaits they answer."""

from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from starpulse.actor.adapters.inbound.task_actor_shared import _ONE_TRY, BOARD, HOLDER_RESUME, _run_left, logger
from starpulse.actor.model import derivation
from starpulse.actor.model.derivation import TERMINAL, epoch
from starpulse.board.adapters.holder_idle import HARNESS_MACHINE
from starpulse.board.model.rollup import checks_verdict
from starpulse.pulls.adapters.inbound.pull_deliveries import apply_merge
from starpulse.pulls.adapters.inbound.pull_reader import JUDGED
from starpulse.pulls.adapters.outbound.pull_requests import PULL_URL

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
        link: Callable[[str, str], None],
        awaits: Sequence[str],
        owner_source: str,
        live_pull: Callable[[str, int], Mapping[str, Any]] | None,
    ) -> None:
        #: GitHub's pull request now, read once before an idle settle parks a task on one the store still holds open.
        self._live_pull = live_pull
        self._owner_source = owner_source
        #: The machines whose unfinished placement of a task holds its settled session (`awaits`).
        self._awaiting = tuple(awaits)
        self._link = link
        self._branches_read: set[str] = set()
        #: The pull requests linked by the incident owner their title names, so an unlinked one is not linked again.
        self._titles_linked: set[str] = set()
        #: What each pull request last read as, so a refresh that changed nothing derives nothing.
        self._pull_states: dict[str, tuple[str, str | None, bool, str, str, str, str, int, bool]] = {}
        self._store_rev = store.rev

    def _merge_after_entry(self: TaskActor, agent: dict[str, Any], merged: float | None) -> bool:
        # a merge before a parked task's entry waited on the operator, and one before a reopen is no new delivery
        roles = self._feed.roles
        floors = {
            roles.working: derivation.work_floor(self._port, agent),
            roles.attention: derivation.entered(agent),
        }
        return merged is not None and merged >= floors.get(agent["state"], 0.0)

    def pulls_changed(self: TaskActor) -> None:
        """Re-derive the tasks whose pull requests read differently since the last call; the server calls it after each
        projection of the pull request store."""
        observed = self._clock()
        with self._pressing(), self._lock:
            touched = self._read_pulls()
            if self._store.rev != self._store_rev:  # a pin bump is no pull request any task cites
                self._store_rev = self._store.rev
                touched |= self._pin_held
            self.touch(self._webhooks(touched, "pull requests projected"), observed)

    def merge_received(self: TaskActor, received_at: float) -> None:
        """Re-derive the tasks whose pull requests changed, on the caller's thread: the merge webhook received at
        `received_at` (wall time) moves its task without waiting on the save's entry, a projection or older deliveries,
        any of which may still land the move first. A failure is logged, never raised to the consumer."""
        observed = self._clock()
        with self._events:
            self._merging += 1
        try:
            with self._pressing(), self._lock:
                self.metrics.merge_lock_wait.observe(self._clock() - observed)
                self.metrics.merge_receipt_lock.observe(max(0.0, self._wall() - received_at))
                self.touch(self._webhooks(self._read_pulls(), "merge webhook"), observed)
        except Exception:
            logger.exception("task actor: cannot derive the tasks of a merge webhook")
        finally:
            with self._events:
                self._merging -= 1
                self._events.notify_all()

    def _derive_main_readers(self: TaskActor) -> None:
        """Re-derive every open task whose checks read main's health (`_reads_main`), on the caller's thread. A failure is
        logged, never raised to the consumer."""
        observed = self._clock()
        try:
            with self._pressing(), self._lock:
                names = [name for name in self._seen if self._reads_main(name)]
                self._unsettle(names)  # main's health is no fact a digest holds
                self.touch(self._webhooks(names, "main checks run"), observed)
        except Exception:
            logger.exception("task actor: cannot derive the tasks that read main's health")

    def _reads_main(self: TaskActor, name: str) -> bool:
        """Whether the task owns a failure or waits on a task that does: the two checks that read main's health."""
        return self._owns_failure(name) or any(map(self._owns_failure, self._seen[name][1]))

    def _link_branches(self: TaskActor) -> set[str]:
        """Link each pull request seen once whose branch names an open task and that no task links: a task's session
        asks for no link when another opened the pull request, or the task is not held. A task may deliver several."""
        keys, linked = self._feed.keys, set[str]()
        if keys is None:
            return linked
        for record in self._store.find(held_only=True, bodies=False):
            url = f"https://github.com/{record['repo']}/pull/{record['number']}"
            if url in self._branches_read or url in self._by_pr:
                continue
            name = keys.for_branch(record.get("headRefName"))
            if name in self._branches_unheld:
                continue
            if name is not None and not self._feed.is_open(name):
                self._branches_unheld.add(name)  # the task may be created after its pull request
                continue
            self._branches_read.add(url)
            if name is not None and not self._feed.is_done(name):  # a finished task's branch is a reused one
                self._link(name, url)
                linked.add(name)
        return linked

    def _link_incident_fixes(self: TaskActor) -> set[str]:
        # A fix shipped without deliver: no task links it and its branch names none, so its title pairs it with the
        # open incident owner it names, when it merged since the incident opened.
        keys, linked = self._feed.keys, set[str]()
        if keys is None:
            return linked
        for record in self._store.find(state="MERGED", held_only=True, bodies=False):
            url = f"https://github.com/{record['repo']}/pull/{record['number']}"
            if not record["mergedAt"] or url in self._by_pr or url in self._titles_linked:
                continue
            if keys.for_branch(record.get("headRefName")) is not None:  # the branch's task owns it
                continue
            # only the tasks the title names are read, so a pull request update never costs a board read
            for name in {match[0] for match in keys.key.finditer(record["title"])}:
                scope = self._incident_scope(self._feed.task(name, lean=True))
                # an incident recorded before the open time was kept takes any merge
                if scope and epoch(record["mergedAt"]) >= scope.get("at", 0):
                    self._link(name, url)
                    self._titles_linked.add(url)
                    linked.add(name)
        return linked

    def _read_pulls(self: TaskActor) -> set[str]:
        """The tasks linking a pull request whose state changed since it was last read."""
        touched = self._link_branches() | self._link_incident_fixes()
        for url, names in tuple(self._by_pr.items()):
            if self._pull_states.get(url) != (state := self._pull_state(url)):
                self._pull_states[url] = state
                touched |= names
        return touched

    def _record(self: TaskActor, url: str) -> dict[str, Any] | None:
        return self.reads.record(url)

    def _hand_in(self: TaskActor, url: str, why: str, settle: Callable[[], bool | None] = lambda: None) -> None:
        """Run `settle` and derive the tasks citing `url` once a read made off the lock has its answer, unless `settle`
        says the answer changed nothing."""
        try:
            with self._pressing(), self._lock:
                if self._noticing_ended:  # a move made after the notices close would miss its hook
                    return
                if settle() is False:
                    return
                self._pull_revision += 1
                self._pull_states[url] = self._pull_state(url)
                if not self._noticing_ended:  # a move made after the notices close would miss its hook
                    self.touch(self._webhooks(sorted(self._by_pr.get(url, ())), why))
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
        return (
            record["state"],
            record["mergeSha"],
            record["isDraft"],
            record["headRefOid"],
            record["mergeable"],
            checks_verdict(
                record["state"], record["checks"], record["headRefOid"], record["rollup"], record["requiredChecks"]
            ),
            record.get("updatedAt") or "",
            record["threads"],
            any(check["result"] == "pending" for check in record["requiredChecks"]),
        )

    def _heads(self: TaskActor, agent: dict[str, Any]) -> dict[str, str]:
        """The head of each own pull request of the task the store holds."""
        records = {url: self._record(url) for url in self._own_prs(agent)}
        return {url: record["headRefOid"] for url, record in records.items() if record}

    def _apply_unseen_merge(self: TaskActor, name: str) -> None:
        """Before the settle that would park `name`, store the merge GitHub reports now for a ready pull request of its
        own, as GitHub can first send the `closed` delivery minutes after the merge. A failed read says nothing."""
        with self._lock:
            agent = self._feed.task(name, lean=True)
            if self._live_pull is None or not agent:
                return
            _, count = self._memory.resumes(name, self._nudge_key(agent))
            if count < _ONE_TRY:
                return
            records = [self._record(url) for url in self._own_prs(agent)]
        for record in records:
            if not record or record["state"] != "OPEN" or record["isDraft"]:
                continue
            repo, number = record["repo"], record["number"]
            try:
                pull = self._live_pull(repo, number)
                if pull.get("merged"):
                    apply_merge(self._store, repo, number, pull, self._wall())
            except Exception as error:
                logger.warning("task actor: cannot read whether %s#%s merged: %s", repo, number, error)

    def _branch_pull(self: TaskActor, name: str) -> bool:
        """Whether a pull request, in any state, is headed by the branch `name` names."""
        keys = self._feed.keys
        pulls = self._store.find(bodies=False) if keys else ()
        return any(keys.for_branch(pull.get("headRefName")) == name for pull in pulls)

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
            state, _, draft, _, mergeable, checks, _, _, required_running = self._pull_state(url)
            unjudged = state == "OPEN" and not draft and checks == "pass" and mergeable not in JUDGED
            # a rerun's checks report before the head's rollup leaves `failing`: a required check still running is a wait
            running = checks == "pending" or checks == "failing" and required_running
            if not state or state == "OPEN" and running and mergeable != "CONFLICTING" or unjudged:
                # no state: the pulls consumer lags the delivery; a conflicting head runs no checks; green checks with
                # mergeability still computing hold Review, whose read lands as the event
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

    def _judged_on(self: TaskActor, name: str) -> str:
        """Each own pull request of `name`, with the head and checks verdict the store holds."""
        agent = self._feed.task(name, lean=True)
        states = {url: self._pull_state(url) for url in self._own_prs(agent)} if agent else {}
        return ", ".join(f"{url} at {state[3][:12]} checks {state[5]}" for url, state in states.items())

    def _owns_failure(self: TaskActor, task_id: str) -> bool:
        if not (self._owner_source and self.reads.watches_main):
            return False
        return str((self._read(task_id) or {}).get("source") or "").startswith(self._owner_source)
