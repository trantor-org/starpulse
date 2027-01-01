"""Tasks waiting on event subjects and commits: who waits, and which event releases them."""

from collections.abc import Callable, Collection, Sequence
from typing import TYPE_CHECKING, Any

from starpulse.actor.adapters.inbound.shared import logger
from starpulse.actor.model import TaskTouched, Trigger, derivation
from starpulse.board.model import start_criteria
from starpulse.event_log.tasks.incident_scope import alert_subject, wait_key
from starpulse.pulls.model.pins import Pins, Repo
from starpulse.pulls.ports.stored_pulls import stored_pull

if TYPE_CHECKING:  # annotation only
    from starpulse.actor.adapters.inbound.task_actor import TaskActor


class UntilEventMixin:
    def _init_until_event(
        self,
        pins: Pins | None,
        board_repo: str | None,
        repos: Sequence[Repo],
        latest: Callable[[str, float], bool] | None,
        latest_sha: Callable[[str], str | None] | None,
        bus_board: str,
    ) -> None:
        self._bus_board = bus_board  # the board token of the bus subjects
        self._latest = latest
        self._latest_sha = latest_sha
        self._pins = pins
        self._board_repo = (
            board_repo  # the repository whose pull requests read as a bare `PR #N`; another repo links its URL
        )
        self._children = tuple(repo.name for repo in repos)

    def _resolved_subject(self: TaskActor, alert: str) -> str:
        return alert_subject(self._bus_board, alert, "resolved")

    def _waited_on(self: TaskActor, agent: dict[str, Any]) -> tuple[tuple[str, ...], dict[str, Any], frozenset[str]]:
        """The event subjects, commit waits and accepting subjects `agent` waits on in a gated lane, and in Needs
        attention the resolve of the alert its ask names."""
        if agent["state"] == self._feed.roles.attention and (alert := (agent.get("ask") or {}).get("alert")):
            return (self._resolved_subject(alert),), {}, frozenset()
        gate = start_criteria.subjects(agent["start_criteria"]) if agent["state"] in self._gated_lanes else ()
        commits = start_criteria.commits(agent["start_criteria"]) if gate else {}
        accepted = start_criteria.accepting_met(agent["start_criteria"]) if gate else frozenset()
        return gate, commits, accepted

    def _watched(self: TaskActor, name: str, gate: Any, commits: Any, accepted: Any) -> bool:
        """Whether the index already holds these waits for `name`; reads no lock."""
        return (
            gate == self._watching.subjects.get(name, ())
            and commits == self._watching.commits.get(name, {})
            and accepted == self._watching.accepts.get(name, frozenset())
        )

    def _watch(self: TaskActor, name: str, agent: dict[str, Any]) -> bool:
        """Index the event subjects `agent` waits on (`_waited_on`); True when they differ from the last call's. A
        subject heard since the park counts, so an event racing the park releases at once; an earlier event counts only
        if `accept_met`. A commit wait counts any recorded build containing the commit, before or after the park."""
        gate, commits, accepted = self._waited_on(agent)
        if self._watched(name, gate, commits, accepted):
            return False
        entered = derivation.entered(agent)
        self._unwatch(name)
        self._watching.subjects[name] = gate
        self._watching.parked[name] = entered
        if accepted:
            self._watching.accepts[name] = accepted
        if commits:
            self._watching.commits[name] = commits
        for subject in gate:
            self._watching.until.setdefault(wait_key(subject), set()).add(name)
        try:  # read after the index, so an event the follower found no wait for was recorded before this read
            heard = {
                subject
                for subject in gate
                if (
                    self._milestone_met(milestone, name)
                    if (milestone := start_criteria.milestone_of(subject))
                    else self._happened(subject, commits.get(subject), 0.0 if subject in accepted else entered)
                )
            }
        except BaseException:
            self._unwatch(name)  # no partial index: the next watch indexes the gate again
            raise
        logger.info("task actor: %s waits on %s, already heard %s", name, sorted(gate), sorted(heard))
        if heard:
            self._watching.heard[name] = heard
        return True

    def _happened(self: TaskActor, subject: str, commit: str | None, since: float) -> bool:
        """Whether `subject`'s last event is recorded at or after `since`; a wait on `commit` ignores `since` and is met
        by any recorded build containing it, before or after the park."""
        if commit is not None:
            return self._latest_sha is not None and self._contains(self._latest_sha(subject), self._merge_of(commit))
        return self._latest is not None and self._latest(subject, since)

    def _unwatch(self: TaskActor, name: str) -> None:
        for key in {wait_key(subject) for subject in self._watching.subjects.pop(name, ())}:
            self._watching.until[key].discard(name)
            if not self._watching.until[key]:
                del self._watching.until[key]
        self._watching.heard.pop(name, None)
        self._memory.keep(name, heard_at=None)
        self._watching.parked.pop(name, None)
        self._watching.commits.pop(name, None)
        self._watching.accepts.pop(name, None)

    def event_seen(self: TaskActor, subject: str, sha: str | None = None, at: float | None = None) -> None:
        """Derive the tasks waiting on `subject` again: the first event on a subject they wait on releases them.

        A task parked for a commit is released only by an event whose `sha` build contains that commit, whenever the
        event was recorded: the containment is its proof, as `_happened` counts. Any other event recorded at `at`,
        before a park that does not `accept_met`, releases nothing, however late the follower hands it over (a replay
        after a restart, a lagging reader)."""
        key = wait_key(subject)
        if (
            key not in self._watching.until
        ):  # no lock: a derive holds it for seconds, and _watch reads what was heard after it indexes
            logger.info("task actor: event %s matched waiting tasks none", subject)
            return
        with self._lock:
            matched: dict[str, set[str]] = {}  # a task -> its own spellings of `subject`
            for name in self._watching.until.get(key, ()):
                commits = self._watching.commits.get(name, {})
                if waited := {
                    own
                    for own in self._watching.subjects[name]
                    if wait_key(own) == key
                    and (
                        self._contains(sha, self._merge_of(commit))
                        if (commit := commits.get(own)) is not None
                        else at is None
                        or at >= self._watching.parked.get(name, 0.0)
                        or own in self._watching.accepts.get(name, ())
                    )
                }:
                    matched[name] = waited
            names = sorted(matched)
            logger.info("task actor: event %s matched waiting tasks %s", subject, names or "none")
            for name in names:
                self._hear(name, matched[name])
            self.touch([TaskTouched(name, Trigger.ON_ALERT, subject) for name in names])

    def _hear(self: TaskActor, name: str, subjects: Collection[str]) -> None:
        self._watching.heard.setdefault(name, set()).update(subjects)
        self._memory.keep(name, heard_at=self._memory.of(name).get("heard_at") or self._wall())

    def _hear_saved_pulls(self: TaskActor, numbers: Collection[int]) -> set[str]:
        """The tasks whose `pr.<n>` wait on one of `numbers` the store now answers: the event can reach the follower
        before the store holds what it says, and does not repeat. Call under the lock."""
        saved = {str(number) for number in numbers}
        answered: set[str] = set()
        for key, names in self._watching.until.items():
            parts = key.split(".")
            if parts[2:3] != ["pr"] or parts[3] not in saved:
                continue
            for name in names:
                if met := {
                    own
                    for own in self._watching.subjects[name]
                    if wait_key(own) == key and self._happened(own, None, self._watching.parked[name])
                }:
                    self._hear(name, met)
                    answered.add(name)
        return answered

    def milestone_settled(self: TaskActor, milestone: str, moved: str, *, left: bool = False) -> None:
        """Derive again the Waiting task on `milestone` that the move of `moved` to Done or Archived left the one open
        task in it: `moved` is the other task the wait needs. A `moved` that `left` the milestone is not, so the wait
        must be met without it."""
        subject = start_criteria.milestone_wait(milestone)
        if not (waiting := self._watching.until.get(wait_key(subject))):
            return
        with self._lock:
            open_ = {other for other, state in self.in_milestone(milestone, moved).items() if not self._settled(state)}
            names = sorted(
                name for name in waiting if open_ <= {name} and (not left or self._milestone_met(milestone, name))
            )
            logger.info("task actor: milestone %s settled for Waiting tasks %s", milestone, names or "none")
            for name in names:
                self._hear(name, (subject,))
            self.touch([TaskTouched(name, Trigger.ON_EXIT, subject) for name in names])

    def in_milestone(self: TaskActor, milestone: str, skip: str) -> dict[str, str]:
        """The state of each open task of `milestone` but `skip`, by id."""
        wanted = milestone.casefold()
        return {
            other["id"]: other["state"]
            for other in self._feed.open_tasks(("milestone",))
            if other["id"] != skip and other["milestone"].casefold() == wanted
        }

    def _settled(self: TaskActor, state: str) -> bool:
        return state in (self._feed.roles.done, self._feed.roles.final)

    def _milestone_met(self: TaskActor, milestone: str, name: str) -> bool:
        """Whether `milestone` holds a task besides `name` and every one of them is Done or Archived."""
        others = self.in_milestone(milestone, name)
        if not all(map(self._settled, others.values())):
            return False
        return (
            bool(others)
            or bool(self._feed.milestone_counts().get(milestone))
            or self._feed.archived_count(milestone) > 0
        )

    def _merge_of(self: TaskActor, commit: str) -> str | None:
        """`commit`, or for a task key the merge commit of that task's latest merged pull request (by merge time), None before one. A
        settled task counts."""
        keys = self._feed.keys
        name = keys.canonical(commit) if keys else commit
        agent = self._feed.held(name, lean=True)
        if agent is None:
            return commit
        records = [record for url in agent["prs"] if (record := stored_pull(self._store, url))]
        latest = sorted(records, key=lambda record: record["verdict"]["merged_at"] or "", reverse=True)
        return next((sha for record in latest if (sha := record["verdict"]["merge_commit"])), None)

    def _contains(self: TaskActor, sha: str | None, commit: str | None) -> bool:
        if not (sha and commit and self._pins and self._board_repo):
            return False
        return any(self._pins.reaches(repo, commit, sha) for repo in self._commit_repos(self._board_repo))

    def _commit_repos(self: TaskActor, board_repo: str) -> dict[str, None]:
        """The repositories that may hold a waited commit, the board's first: then, under its owner, the `[[repos]]`
        entries and those the pull store holds."""
        owner = f"{board_repo.partition('/')[0]}/"
        return dict.fromkeys(
            [
                board_repo,
                *(f"{owner}{name}" for name in self._children),
                *(repo for repo in self._store.repos() if repo.startswith(owner)),
            ]
        )
