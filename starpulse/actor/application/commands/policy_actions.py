"""What the task actor does for a moment a policy binds to: the bindings of the policies that are on that it matches, and
the actions they name, each counted on `/metrics` as `starpulse_policy_actions_total`.

A moment arrives as an entry the engine raised (`event_log.readers.moments`): a task Event or a machine's move. The task's facts
are read from its row as it stands when the action runs, so no History is read. Each action is kept in
actor history (`event_log.store.actor_history`): a failed one raises the task's `failed_action` moment and is never
taken again. The moment is acked after its actions, so one cut short by a crash is handed again, and only an action with
no ended entry is taken. Every write is made as the task actor.

The built-in starter opens a session the same way (`launch`): the facts of the launch are recorded one by one, and the
rules on them make the workspace and launch.
"""

import logging
import re
import threading
import time
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from contextvars import ContextVar
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any, NamedTuple, Protocol
from uuid import uuid4

from prometheus_client import Counter, generate_latest
from sqlalchemy import Engine, select

from starpulse.actor.application.commands import check_results
from starpulse.actor.model import derivation
from starpulse.actor.ports.board_reads import TaskLinkReads
from starpulse.board.model.acceptance import ADD_CRITERION
from starpulse.board.model.bindings import policy_of, tokens
from starpulse.board.model.board_feed import BoardFeed
from starpulse.board.model.markdown import ARCHIVED_PREFIX, attention_ask
from starpulse.board.model.milestone_moves import TASKLESS
from starpulse.board.model.task_fields import FIELD_NAMES
from starpulse.board.model.writes import TASK_ACTOR, Raced, Written, chain_depth, chained, locked
from starpulse.contracts.events.adapter_records import StartFailedError
from starpulse.contracts.policies.triggers import triggers_of
from starpulse.contracts.pulls.pull_urls import pull_url
from starpulse.contracts.requests.filters import Term
from starpulse.contracts.tasks.risk import risk_state
from starpulse.contracts.values.pull_values import TaskLinkRole
from starpulse.contracts.values.record import REASON_CAP
from starpulse.contracts.values.state_values import LaunchState
from starpulse.contracts.values.store_values import RESULT_FIELD, ActionOutcome, CheckVerdict, SessionState
from starpulse.event_log.asks import start_requests
from starpulse.event_log.log import changes, events
from starpulse.event_log.log.event_log import Entry, EventLog
from starpulse.event_log.metrics import series
from starpulse.event_log.readers import moments
from starpulse.event_log.readmodel import rows, task_uuid
from starpulse.event_log.readmodel.queries import PLAIN_KIND
from starpulse.event_log.readmodel.read_model import ReadModel
from starpulse.event_log.sessions import tasks as session_tasks
from starpulse.event_log.state.bucket import Bucket
from starpulse.event_log.store.actor_history import HELD_KINDS, SETTLE_KINDS, ActorHistory
from starpulse.event_log.store.check_results import CheckResults
from starpulse.event_log.store.policy_registry import PolicyRegistry, kept
from starpulse.event_log.store.workspaces import WorkspaceRecords
from starpulse.harness.model.harness import LAUNCH
from starpulse.pulls.model.decision import LAUNCH_STEPS, Running, Skip, compiled, decide, matching, told
from starpulse.pulls.model.hooks import BOARD, TEARDOWN, Said, edges_of, task_hooks, transition, unwaiting_hooks
from starpulse.pulls.model.verdict import card
from starpulse.pulls.ports.forge import Forge, ForgeState
from starpulse.pulls.ports.stored_pulls import CitedPulls
from starpulse.sessions.ports.multiplexer import Multiplexer, called_for, project_on
from starpulse.sessions.ports.session import SessionHost, SessionRefused
from starpulse.sessions.workspace import (
    NO_WORKSPACE,
    HeldSession,
    Workspaces,
    WorkspaceSettings,
    command_run,
    route_run,
)

__all__ = [
    "ACTIONS_METRIC",
    "EARLY_ENDS_METRIC",
    "SKIPPED_METRIC",
    "MESSAGE_CAUSES",
    "Moment",
    "PolicyActions",
]

logger = logging.getLogger(__name__)

ACTIONS_METRIC = "starpulse_policy_actions_total"
SKIPPED_METRIC = "starpulse_policy_actions_skipped_total"
EARLY_ENDS_METRIC = "starpulse_ends_before_settle_total"
#: The facts a launch records, in order, as (event, from, to) of the launch machine.
_LAUNCH_FACTS = (
    ("START_ASKED", LaunchState.IDLE, LaunchState.ASKED),
    ("ROOM_FOUND", LaunchState.ASKED, LaunchState.ADMITTED),
    ("WORKSPACE_READY", LaunchState.ADMITTED, LaunchState.READY),
)

#: The tasks whose start under way already has a failed run for a service that did not answer: the task actor sets it
#: around each try, so a retry that meets the same silence records no second one.
SILENCE_RECORDED: ContextVar[set[str] | None] = ContextVar("silence_recorded", default=None)

#: A moment's task as its row stands, the hook points it raises and the pull request it names.
Moment = tuple[dict[str, Any], list[dict[str, Any]], tuple[str, int] | None]

#: Whether the operator's last message keeps a task's sessions: (task, their ids, when it was written after a time,
#: whether what it holds back will stop them).
Keeps = Callable[[str, Collection[str], Callable[[float], float | None], bool], bool]

#: The `session_due` causes whose session only hears something: a `send_message` rule answers one as a `wake` does.
MESSAGE_CAUSES = frozenset({"answer", "question", "blocker_done", "criteria_owed", "review_refused"})
#: The actions that write the board, whose failure naming a locked database is the store's: held up, not failed.
_BOARD_WRITES = ("set_task_field", "add_criterion", "create_task")
#: How a held `launch` run waiting on a held stop of its task is marked, before the prompt it is to start with.
_AFTER_STOP = "after-stop:"
#: How a waiting `wake` run's words are marked among the held runs.
_WAKE_WORDS = "wake-words:"


def _held_by(entry: Entry) -> str:
    """What a run that a pass over `entry` holds up is kept under."""
    return f"{entry.stream}:{entry.event_id}"


class Due(NamedTuple):
    """The rules a `session_due` change matched that the task actor carries out: the words they say, whether one of them
    is a `wake`, which alone may restart a stopped session, and what becomes of their runs."""

    words: str  # empty to reopen with nothing to read
    wakes: bool
    ended: Callable[[str | None], None]  # ends each run: done, or failed with the reason given
    dropped: Callable[[], None]  # takes each back: the try was only held up, and the next raises its own


class DueRules(Protocol):
    """The rules that decide which sessions the task actor restarts and messages on its own, as `PolicyActions` reads
    them."""

    def has_due(self, name: str, cause: str, *, restarts: bool = False) -> bool: ...

    def due(
        self,
        name: str,
        cause: str,
        starts: Callable[[str, str, str], None],
        moves: Callable[[str, str, str, str, bool, Said], bool],
        keeps: Keeps,
        reason: str = "",
    ) -> Due | None: ...


def _due(cause: str) -> dict[str, Any]:
    return {"point": "task_change", "field": "session_due", "value": cause}


def _carried(cause: str, *, restarts: bool = False) -> tuple[str, ...]:
    """The kinds of action the task actor carries out itself for `cause`, only a `wake` where it restarts a session."""
    return ("wake", "send_message") if cause in MESSAGE_CAUSES and not restarts else ("wake",)


def _joined(said: Iterable[str]) -> str:
    """What several `wake` rules say at once, each line said once."""
    return "\n".join(dict.fromkeys(filter(None, said)))


def _filled(text: str, task: str, reason: str) -> str:
    return text.replace("{task}", task).replace("{reason}", reason)


def _said(action: Mapping[str, Any], task: Mapping[str, Any]) -> Said:
    """What `action` says of `task`, each `{task}` its key and each `{reason}` the failed action's reason."""

    def filled(text: str) -> str:
        return _filled(text, task["id"], task.get("failure_reason", ""))

    ask = action.get("ask")
    return Said(
        filled(action.get("reason") or ""),
        ask
        and attention_ask(
            filled(ask["happened"]),
            filled(ask["blocker"]),
            [filled(each) for each in ask["options"]],
            filled(ask["question"]),
        ),
        task.get("failed_action", ""),
    )


def _archive_reason(comments: Sequence[Mapping[str, Any]]) -> str:
    """The reason an archive records: the comment written just before it, empty when it gave none."""
    text = str(comments[-1].get("text", "")) if comments else ""
    return text.removeprefix(ARCHIVED_PREFIX).strip() if text.startswith(ARCHIVED_PREFIX) else ""


def _ended(task: Mapping[str, Any]) -> Any:
    """When `task` ended, None or False while it has not."""
    # a move straight into the final state archives a task and stamps neither time, so its entry names that end
    return task.get("completed_on") or task.get("archived_on") or (task.get("archived") and task.get("entered_on"))


def _commented(comment: str | None, reason: str) -> str | None:
    """`comment` with each `{reason}` the archive reason, or "no reason given" when it gave none."""
    return comment and comment.replace("{reason}", reason or "no reason given")


#: A machine run that names a pull request.
_PULL_RUN = re.compile(r"([^\s#]+/[^\s#]+)#(\d+)")


def _name_passed_on(rows: Sequence[session_tasks.Listed], row: session_tasks.Listed, holder: str) -> bool:
    """Whether another session may have the terminal name of `row` now, as a far session is closed and asked by it: one
    bound later, one still open, such as an older one reopened, or the holder's."""
    named = [each for each in rows if (each.account, each.terminal) == (row.account, row.terminal)]
    return named[-1] != row or any(
        each != row and (session_tasks.is_open(each) or holder in (each.session, each.runs)) for each in named
    )


#: Seconds after a session is bound in which what was typed into it is the prompt it was opened with.
_OPENING_S = 60


def _operator_wrote(host: SessionHost, row: session_tasks.Listed) -> bool:
    """Whether the operator's message keeps the session of `row`: one written within their window of it, and after the
    session's opening, whose prompt the board typed."""
    since = time.time() - derivation.OPERATOR_WINDOW_S
    if row.bound_on:
        since = max(since, row.bound_on.timestamp() + _OPENING_S)
    return host.user_wrote_at(row.runs, since) is not None


def _born_ended(engine: Engine, session: str) -> bool:
    """Whether the dispatch of `session` bound it ended, another session having the task's live row: no task has taken it
    since, which would have made its row live."""
    if (found := session_tasks.session_row(engine, session)) is None:
        return False
    row = found[1]
    return row.ended_on is not None and row.ended_on == row.dispatched_on


def _result_fields(reads: Sequence[tuple[str, str]], subject: str) -> list[str]:
    """The fields of `subject` in `reads` that read a named result."""
    return [field for named, field in reads if named == subject and field.startswith(RESULT_FIELD)]


def _overall(verdicts: Sequence[str | None]) -> str | None:
    """One verdict of a result over several pull requests: `FAIL` if any is, else `ERROR` if any is, else `PASS` where
    there is one and every one passes, else None."""
    for worst in (CheckVerdict.FAIL, CheckVerdict.ERROR):
        if worst in verdicts:
            return worst
    passed = bool(verdicts) and all(verdict == CheckVerdict.PASS for verdict in verdicts)
    return CheckVerdict.PASS if passed else None


class PolicyActions:
    def __init__(
        self,
        log: EventLog,
        feed: BoardFeed,
        edit: Callable[..., Written] | None,
        *,
        machines: Mapping[str, Mapping[str, Any]],
        pulls: CitedPulls,
        links: TaskLinkReads,
        bucket: Bucket,
        state: ForgeState | None = None,
        cwd: Path | None = None,
        commands_in: Path | None = None,
        forge: Forge | None = None,
        sessions: SessionHost | None = None,
        create: Callable[..., Written] | None = None,
        milestone: Callable[[str], Mapping[str, Any] | None] | None = None,
        workspace: WorkspaceSettings = NO_WORKSPACE,
        decides_starts: bool = False,
        held: Callable[[str], Sequence[HeldSession]] = lambda task: (),
        adapters: Mapping[tuple[str, str], Multiplexer] | None = None,
    ) -> None:
        self._log = log
        self._feed = feed
        self._editor = edit
        self._machines = machines
        self._read_model = ReadModel(log.engine)
        self._pulls = pulls
        self._state = state
        self._cwd = (
            commands_in or cwd or Path.cwd()
        ).absolute()  # unresolved, so a link a release moves is followed at each run
        self._adapters = adapters or {}
        self._forge = forge
        self._sessions = sessions
        self._create = create
        self._milestone = milestone
        self._links = links
        self._policies = PolicyRegistry(log.engine)
        self._runs = ActorHistory(log.engine)
        self._checks = CheckResults(log.engine)
        project = (cwd or Path.cwd()).resolve()
        self._workspaces = Workspaces(WorkspaceRecords(log.engine), workspace, project, adapters)
        self._held = held  # each session of a task, by UUID, as its workspace reaches it
        self._revision = kept(log)
        self._on_lock = threading.Lock()
        self._on: tuple[tuple[Any, ...], Running] | None = None
        self.registry = series.registry("policy_actions")
        self._counted = Counter(
            ACTIONS_METRIC,
            "Actions the task actor took for a policy binding, by outcome.",
            ["policy", "binding", "action", "outcome"],
            registry=self.registry,
        )
        self._skipped = Counter(
            SKIPPED_METRIC,
            "Runs of a policy binding the chain limit refused, by policy and binding.",
            ["policy", "binding"],
            registry=self.registry,
        )
        self._early_ends = Counter(
            EARLY_ENDS_METRIC, "Tasks that ended while a session of theirs was still working.", registry=self.registry
        )
        self._ends_seen: set[str] = set()  # by teardown key, so only an end's first moment can count it as early
        self._waking: set[str] = set()  # wake runs being told, so a later moment wakes nobody twice
        self._trying: set[str] = set()  # the runs of a `launch`'s steps being tried now, which only that try ends
        self._bucket = bucket
        self._held_runs = start_requests.held_runs(bucket)  # read once: only this writes them
        self.stopping = threading.Event()  # set once the server stops: a moment then begins no further binding's action
        self.decides_starts = decides_starts  # whether `launch` makes the board's starts, so each waits for room

    def launch(
        self,
        task: str,
        start: Callable[[], str],
        route: Multiplexer | None = None,
        account: tuple[str, str] | None = None,
    ) -> str:
        """Start `task`'s session by `start` as the rules say: record the launch's facts in order and run each
        `make_workspace` or `launch` rule bound to one, `WORKSPACE_READY` only once a workspace rule ran.
        `route` reaches the machine of `account` the session starts on, where its workspace is made.
        `StartFailedError` when a workspace is not made or no rule launches."""
        stream = self._stream(task)
        row = self._row(stream) or {"id": task, "uuid": stream}  # a task asked for before its row is read
        made = False
        for event, source, target in _LAUNCH_FACTS:
            if event == "WORKSPACE_READY" and not made:
                break
            self._fact(event, task)
            for policy, version, binding in self._bound(transition(LAUNCH.name, event, source, target), row):
                kind = binding["action"]["kind"]
                if kind not in LAUNCH_STEPS:
                    continue
                run = self._open_start(row, policy, version, binding)
                self._trying.add(run)
                try:
                    started = start() if kind == "launch" else ""
                    failed = None if kind == "launch" else self._workspace(kind, row, route, account)
                except Exception as error:
                    self._end_step(run, task, str(error))
                    raise
                finally:
                    self._trying.discard(run)
                new = self._end_step(run, task, failed)
                if kind == "launch":
                    return started
                if failed is not None:
                    if new and not start_requests.held_up(failed):
                        self._fact("WORKSPACE_FAILED", task, reason=failed)
                    raise StartFailedError(f"the workspace of {task} was not made: {failed}")
                made = True
        raise StartFailedError(f"no rule of the policy launches a session for {task}")

    def _end_start(self, runs: Sequence[str], refusal: str | None, note: str | None = None) -> None:
        """End the runs of a start: done, or failed with `refusal`. One that only holds the start up leaves them
        waiting, held for its next try, so a held answer is never written as a failure. One for a finished task ends them
        done, with the refusal as their note."""
        if refusal is not None and start_requests.refused_finished(refusal):
            self._end(runs, None, refusal)
            return
        if refusal is None or not start_requests.held_up(refusal):
            self._end(runs, refusal, note)
            return
        for run in runs:
            self._hold(run, "")

    def _end_step(self, run: str, task: str, failed: str | None) -> bool:
        """End the launch step's `run`, or take it back where a retry met a silence the task's start already recorded;
        whether its outcome is new."""
        recorded = SILENCE_RECORDED.get()
        if recorded is not None and failed is not None and start_requests.silent(failed):
            if task in recorded:
                self._runs.drop(run)
                return False
            recorded.add(task)
        self._end_start([run], failed)
        return True

    def _fact(self, event: str, task: str, **data: str) -> None:
        events.publish(LAUNCH.name, event, actor=TASK_ACTOR, task=task, data=data or None, log=self._log)

    def _open_start(self, row: Mapping[str, Any], policy: str, version: str, binding: Mapping[str, Any]) -> str:
        # a held try left its run waiting: the next takes it, so one start is one run however often it is tried
        rule, kind = binding["name"], binding["action"]["kind"]
        run = self._runs.waiting_run(row.get("uuid") or "", policy, rule, kind) or self._runs.open(
            key=f"start:{uuid4().hex}",
            task_id=row.get("uuid"),
            policy=policy,
            version=version,
            rule=rule,
            kind=kind,
            depth=chain_depth() + 1,
        )
        assert run is not None  # a fresh key has no ended run
        self._hold(run, None)
        return run

    def _bound(self, hook: Mapping[str, Any], task: Mapping[str, Any]) -> Iterator[tuple[str, str, Mapping[str, Any]]]:
        """Each action binding on `hook` whose condition holds for `task`, with its policy's name and version."""
        running = self._policies_on()
        for policy, binding, number in matching(running, hook):
            reads = running.conditions.reads(number)
            if running.conditions.holds(number, told(self._facts(reads, task, None), reads)):
                yield policy.document["name"], policy.version, binding

    def run(
        self,
        entry: Entry,
        moment: Moment,
        starts: Callable[[str, str, str], None],
        moves: Callable[[str, str, str, str, bool, Said], bool],
        sleeps: Callable[[str, str], None],
        wakes: Callable[[str, Callable[[], None], str], None],
        keeps: Keeps,
    ) -> None:
        """Carry out the actions of the bindings the moment `entry`, resolved to `moment`, matches; `starts` is how a
        start is handed on, `moves` how a board event moves a task: (task, from state, to state, event, wake, said),
        `sleeps` hears which session is about to be stopped to sleep: (task, holder), and `wakes` how a task's kept
        session is woken: (task, what ends the wake, the words it is told). `keeps` says whether the operator's last
        message holds a stop."""
        running = self._policies_on()
        task, raised, pull = moment
        held_by = _held_by(entry)
        if not running.policies:
            self._sleep_and_wake(task, starts, sleeps, wakes, keeps)
            return
        depth = int(entry.fields.get("depth") or 0)  # the policy actions that led to this moment
        for index, hook in enumerate(raised):
            source = f"{entry.event_id}:{index}" if entry.stream == moments.STREAM else entry.event_id
            self._raise(source, hook, task, running, pull, starts, moves, depth, keeps, held_by, earlier=raised[:index])
        self._stop_held(task, starts, keeps)
        self._tear_down(task, running, starts, moves, keeps, held_by)
        self._sleep_and_wake(task, starts, sleeps, wakes, keeps)

    def carry_out_owed(
        self,
        name: str,
        starts: Callable[[str, str, str], None],
        moves: Callable[[str, str, str, str, bool, Said], bool],
        sleeps: Callable[[str, str], None],
        wakes: Callable[[str, Callable[[], None], str], None],
        keeps: Keeps,
    ) -> None:
        """Carry out the stop, teardown, sleep and wake the task `name` is still owed, each callback as `run` takes it."""
        held_by = f"owed:{name}"
        if task := self._row(self._stream(name)):
            self._stop_held(task, starts, keeps)
            if (running := self._policies_on()).policies:
                self._tear_down(task, running, starts, moves, keeps, held_by)
            self._sleep_and_wake(task, starts, sleeps, wakes, keeps)
        self.give_up(held_by)

    def give_up(self, held_by: Entry | str) -> None:
        """End failed each run held up by `held_by`, a moment's entry or an owed pass, whose pass is over without taking
        it again: nothing else tries it."""
        by = held_by if isinstance(held_by, str) else _held_by(held_by)
        runs = [run for run, moment in list(self._held_runs.items()) if moment == by]
        self._end(runs, "given up: the moment that held it did not try it again")

    def _stop_held(self, task: Mapping[str, Any], starts: Callable[[str, str, str], None], keeps: Keeps) -> None:
        """Carry out `task`'s stops and workspace removals that waited on the operator's last message, once `keeps` holds
        none of its sessions and none is working."""
        if not (uuid := task.get("uuid")) or not (runs := self._runs.waiting(uuid, *HELD_KINDS)):
            return
        if self._working(uuid) or self._kept(task["id"], uuid, keeps, stops="stop" in runs):
            return
        if stops := runs.get("stop"):
            failed = self._session({"kind": "stop"}, task, starts)
            self._launch_stopped(task, starts, failed)  # before the stops end, so a crash between takes both again
            self._end(stops, failed)
        if removals := runs.get("remove_workspace"):
            with called_for(task["id"], "remove_workspace"):
                removed = self._workspace("remove_workspace", task)
            self._end(removals, removed)

    def _launch_stopped(
        self, task: Mapping[str, Any], starts: Callable[[str, str, str], None], unstopped: str | None
    ) -> None:
        """Carry out each `launch` of `task` that waited on its held stop, which failed with `unstopped` or else is done.
        A task parked meanwhile starts nothing: its release goes on with it. A run stays marked until its start is handed
        on or it ends, so one whose hand-over raised is taken again with the stop."""
        for run in self._runs.waiting(task["uuid"], "launch").get("launch", ()):
            if not (held := self._held_runs.get(run, "")).startswith(_AFTER_STOP):
                continue
            if unstopped is not None:
                self._end([run], f"the session was not stopped: {unstopped}")
                continue
            now = self._row(task["uuid"]) or task  # the task may have parked while the stop ran
            if self._feed.roles.keyed(now["state"]) == self._feed.roles.waiting:
                self._end([run], None, "the task is parked")
                continue
            handed: list[tuple[str, str, str]] = []

            def start(*ask: str, handed: list = handed) -> None:
                handed.append(ask)
                starts(*ask)

            with called_for(task["id"], "launch"):
                refused = self._session({"kind": "launch", "prompt": held.removeprefix(_AFTER_STOP)}, task, start)
            if refused is not None or not handed:
                self._end([run], refused)
            else:  # the start handed on ends it (`end_starts`, which passes over a held run)
                self._hold(run, None)

    def wakes_release(self, task: Mapping[str, Any], source: str, target: str) -> bool:
        """Whether a rule wakes the session of `task`, released from `source` into `target`: a `wake` on its leaving the
        wait, or on that move, whose condition holds. With none, its release starts no session and needs no room."""
        moved = {**task, "state": target, "previous": source}
        return any(
            binding["action"]["kind"] == "wake"
            for hook in unwaiting_hooks(edges_of(self._machines.get(BOARD, {})), source, target)
            for *_, binding in self._bound(hook, moved)
        )

    def passes_over(self, task: Mapping[str, Any], source: str, target: str) -> bool:
        """Whether the board binds a `wake` to the release of `task` from `source` into `target`, and none takes it."""
        running = self._policies_on()
        hooks = unwaiting_hooks(edges_of(self._machines.get(BOARD, {})), source, target)
        bound = (binding for hook in hooks for _, binding, _ in matching(running, hook))
        wakes = any(binding["action"]["kind"] == "wake" for binding in bound)
        return wakes and not self.wakes_release(task, source, target)

    def _sleep_and_wake(
        self,
        task: Mapping[str, Any],
        starts: Callable[[str, str, str], None],
        sleeps: Callable[[str, str], None],
        wakes: Callable[[str, Callable[[], None], str], None],
        keeps: Keeps,
    ) -> None:
        """Carry out `task`'s waiting `sleep` and `wake` runs. A sleep stops the task's sessions once none is working and
        `keeps` holds none, and a wake waits for that stop. A wake to work or Review while a sleep is held ends that sleep."""
        if not (uuid := task.get("uuid")) or not (runs := self._runs.waiting(uuid, *SETTLE_KINDS)):
            return
        if due_sleeps := runs.get("sleep", []):
            if self._working(uuid):
                return
            roles = self._feed.roles
            back = "wake" in runs and roles.keyed(task["state"]) in (roles.working, roles.review)
            if self._kept(task["id"], uuid, keeps, stops=not back):
                if not back:
                    return
                self._end(due_sleeps, None, "the task went back to work before its session slept")
                due_sleeps = []
        if due_sleeps:
            holder = str(task.get("assignee") or "")
            sleeps(task["id"], holder)  # before the stop, whose end may be heard any time
            failed: str | None = "the stop raised"
            try:
                failed = self._session({"kind": "stop"}, task, starts)
            finally:  # a holder that runs on was not put to sleep, so its end is a loss
                if failed and self._sessions is not None and self._sessions.running(holder):
                    sleeps(task["id"], "")
            self._end(due_sleeps, failed)
        if due := [run for run in runs.get("wake", []) if run not in self._waking]:
            wakes(task["id"], lambda: self._end(due, None), self._words(task["id"], due))
            self._waking.update(due)

    def _words(self, task: str, runs: Sequence[str]) -> str:
        """What the `wake` rules of `runs` say to `task`'s session: what the moment that raised each run filled, or for
        a run that kept none, its rule's text."""
        kept = {run: held for run in runs if (held := self._held_runs.get(run, "")).startswith(_WAKE_WORDS)}
        named = self._runs.rules([run for run in runs if run not in kept])
        said = [held.removeprefix(_WAKE_WORDS) for held in kept.values()]
        said += [
            _filled(binding["action"].get("text") or "", task, "")
            for policy in self._policies_on().policies
            for binding in policy.document["bindings"]
            if (policy.document["name"], binding["name"]) in named
        ]
        return _joined(said)

    def has_due(self, name: str, cause: str, *, restarts: bool = False) -> bool:
        """Whether a rule would tell `name`'s session for `cause`, restarting it where `restarts`, asked before anything
        is done for that."""
        if not (row := self._row(self._stream(name))):
            return False
        kinds = _carried(cause, restarts=restarts)
        return any(binding["action"]["kind"] in kinds for *_, binding in self._bound(_due(cause), row))

    def due(
        self,
        name: str,
        cause: str,
        starts: Callable[[str, str, str], None],
        moves: Callable[[str, str, str, str, bool, Said], bool],
        keeps: Keeps,
        reason: str = "",
    ) -> Due | None:
        """Raise `session_due` for `name` with `cause`, `reason` the words its rules fill `{reason}` with: each rule on it
        runs as any other, and those the task actor carries out are answered for the caller; None where there is none."""
        if not (row := self._row(self._stream(name))):
            return None
        told_by: list[tuple[str, Mapping[str, Any]]] = []
        source, held_by = f"{cause}:{uuid4().hex}", f"due:{name}"
        hook = {**_due(cause), "data": {"reason": reason}}

        def dropped() -> None:
            for run, _ in told_by:
                self._runs.drop(run)

        try:
            self._raise(source, hook, row, self._policies_on(), None, starts, moves, 0, keeps, held_by, told_by)
        except Exception:
            dropped()  # no `Due` reaches the caller, so nothing else would end them
            raise
        if not told_by:
            return None
        runs = [run for run, _ in told_by]
        words = _joined(action.get("text") or "" for _, action in told_by)
        wakes = any(action["kind"] == "wake" for _, action in told_by)
        return Due(words, wakes, lambda failed: self._end(runs, failed), dropped)

    def _tear_down(
        self,
        task: Mapping[str, Any],
        running: Running,
        starts: Callable[[str, str, str], None],
        moves: Callable[[str, str, str, str, bool, Said], bool],
        keeps: Keeps,
        held_by: str,
    ) -> None:
        """Raise `TEARDOWN` for a moment's task that has ended with no session working or held by `keeps`, or count its
        end as early. The end and the settle each raise a moment, so the second one finds both; the run's key names the end, so each rule
        acts once on it. An end is no step of a chain, so `MAX_CHAIN` never drops its teardown."""
        if not _ended(task) or not (uuid := task.get("uuid")):
            return
        task = {**task, **self._row(uuid)}  # a binding of this moment may have reopened it
        if not (ended := _ended(task)):
            return
        key = f"teardown:{uuid}:{ended}"
        if not self._working(uuid):
            stops = any(binding["action"]["kind"] == "stop" for *_, binding in self._bound(TEARDOWN, task))
            if self._kept(task["id"], uuid, keeps, stops=stops):
                self._ends_seen.add(key)
                return
            self._raise(key, TEARDOWN, task, running, None, starts, moves, 0, keeps, held_by)
        elif key not in self._ends_seen:  # a session that wakes on an end already seen is not early
            self._early_ends.inc()
        self._ends_seen.add(key)

    def _working(self, uuid: str) -> bool:
        """Whether a session of the task `uuid` has not settled."""
        return any(each.state == SessionState.WORKING for each in session_tasks.listed(self._log.engine, uuid))

    def _kept(self, name: str, uuid: str, keeps: Keeps, *, stops: bool) -> bool:
        """Whether the operator's last message to a session of the task `name` that a stop would reach keeps it. `stops`
        is whether what waits on that will stop the session."""
        if (host := self._sessions) is None or not (live := self._unstopped(host, uuid)):
            return False
        wrote_at = host.user_wrote_at

        def wrote(since: float) -> float | None:
            return max((at for s in live if (at := wrote_at(s.runs, since)) is not None), default=None)

        return keeps(name, {each for s in live for each in (s.session, s.runs)}, wrote, stops)

    def _policies_on(self) -> Running:
        """The governing policies that are on, read from the store again only after a policy write: each moment of every
        task asks, and a moment no policy binds to is most of them."""
        with self._on_lock:
            version = self._revision()
            if self._on is None or self._on[0] != version:
                self._on = (version, compiled(self._policies.running_policies()))
            return self._on[1]

    def resolve(self, entry: Entry) -> Moment | None:
        """The task a moment names as its row stands, the hook points it raises and the pull request it names. A policy
        write's entry names none and drops the compiled rules, so each entry after it reads them again."""
        if entry.stream == changes.POLICY:
            with self._on_lock:
                self._on = None
            return None
        fields = entry.fields
        if entry.stream == moments.STREAM:
            archived = fields["type"] == "Archived"
            if not (row := self._row(fields["task"], comments=archived)):
                return None
            if archived:
                row["archive_reason"] = _archive_reason(row["comments"])
            if fields["type"] == "ActionFailed":
                row["failed_action"] = fields["payload"]["kind"]
                row["failure_reason"] = fields["payload"].get("reason") or ""
            board = self._feed.machines.get(BOARD, {})
            hooks = task_hooks(
                fields["type"], fields["payload"], row, row, edges_of(board), self._feed.roles, FIELD_NAMES
            )
            return row, hooks, None
        if fields["machine"] == BOARD:  # a lane move is raised from the task's Event
            return None
        hook = transition(fields["machine"], fields["event"], fields["from"], fields["to"])
        moved = [{**hook, "data": {**(fields.get("data") or {}), "actor": fields.get("actor")}}]
        if fields["machine"] in TASKLESS:  # its run stands in for the task, which a policy write refused to read
            return {"id": fields["run"]}, moved, None
        pull = _pull_of_run(fields)
        name = fields.get("task") or (self._links.delivering(f"change:github:{pull[0]}:{pull[1]}") if pull else None)
        if not name or not (row := self._row(self._stream(name))):
            return None
        return row, moved, pull

    def _stream(self, task: str) -> str:
        """The id of the stream holding the History of the task `task` names."""
        with self._log.engine.connect() as db:
            return db.execute(select(task_uuid.of(task))).scalar_one()

    def _row(self, stream: str, *, comments: bool = False) -> dict[str, Any]:
        """The task as its row stands, its `uuid` the stream's id and its `assignee` the session holding it now; empty
        for a stream with no row."""
        with self._log.engine.connect() as db:
            row, _ = rows.load_at(db, stream, with_comments=comments)
        return {**row, "uuid": stream, "assignee": row["holder"]} if row else {}

    def _raise(
        self,
        source: str,
        hook: Mapping[str, Any],
        task: Mapping[str, Any],
        running: Running,
        pull: tuple[str, int] | None,
        starts: Callable[[str, str, str], None],
        moves: Callable[[str, str, str, str, bool, Said], bool],
        depth: int,
        keeps: Keeps,
        held_by: str,
        told_by: list[tuple[str, Mapping[str, Any]]] | None = None,
        earlier: Sequence[Mapping[str, Any]] = (),
    ) -> None:
        conditions = running.conditions
        left: dict[str, str] = {}  # the state each machine's own post left it in: its read model folds the post later
        asked: set[tuple[str, int]] = set()  # the pull requests this moment has asked a merge of
        for policy, binding, number in matching(running, hook, earlier):
            name = policy.document["name"]
            facts = self._facts(conditions.reads(number), task, pull, hook.get("data"))
            decided = decide(binding, hook, facts, depth, asked, conditions=conditions, number=number)
            if isinstance(decided, Skip):
                if decided.too_deep:
                    self._skipped.labels(name, binding["name"]).inc()
                continue
            action, meeting = binding["action"], decided.pulls
            if field := {"send_message": "text", "launch": "prompt", "wake": "text"}.get(action["kind"]):
                why = str(hook.get("data", {}).get("reason") or task.get("failure_reason", ""))
                if hook.get("field") != "session_due":  # the task actor's own words reach their session whole
                    why = why[:REASON_CAP]
                action = {**action, field: _filled(action.get(field) or "", task["id"], why)}
            if action["kind"] == "launch" and self._reopened(hook, task):
                continue
            if action["kind"] == "merge_pull_requests" and meeting is not None:
                asked.update((record["repo"], record["number"]) for record in meeting)
            if self.stopping.is_set():  # it could be cut off midway: the unacked moment is handed to the next start
                raise Raced("the server is stopping")
            event_id = f"policy:{source}:{name}:{binding['name']}"
            run = self._runs.open(
                key=event_id,
                task_id=task.get("uuid"),
                policy=name,
                version=policy.version,
                rule=binding["name"],
                kind=action["kind"],
                depth=depth + 1,
            )
            if run is None:  # it ended before this moment was handed again
                continue
            if told_by is not None and action["kind"] in _carried(hook["value"]):  # the caller carries it out
                told_by.append((run, action))
                continue
            # a wake is said in a later pass, where `{reason}` is gone, so its words are kept as filled here
            self._hold(run, _WAKE_WORDS + action["text"] if action["kind"] == "wake" else None)
            uuid, stops = task.get("uuid"), action["kind"] == "stop"
            if action["kind"] in HELD_KINDS and uuid and self._kept(task["id"], uuid, keeps, stops=stops):
                continue  # `_stop_held` carries it out
            if action["kind"] == "launch" and uuid and self._runs.waiting(uuid, "stop"):
                self._hold(run, _AFTER_STOP + action["prompt"])  # a session the held stop ends is told nothing
                continue
            handed: list[tuple[str, str, str]] = []

            def start(*ask: str, handed: list = handed) -> None:
                handed.append(ask)
                starts(*ask)

            by = f"policy:{name}/{binding['name']}"
            try:
                # what the action writes is a moment one action deeper
                with chained(depth + 1), called_for(task["id"], action["kind"]):
                    failed = self._act(action, task, event_id, pull, meeting, left, start, moves, by)
            except Exception as error:
                self._wait_if_held(action, run, str(error), held_by)
                if not (isinstance(error, Raced) or locked(str(error))):  # held up, it waits and is taken again
                    self._end([run], str(error))
                raise
            if failed is not None and action["kind"] in _BOARD_WRITES and locked(failed):
                raise Raced(failed)
            self._wait_if_held(action, run, failed or "", held_by)
            # the start a run handed on ends it (`end_starts`), and `_sleep_and_wake` ends a sleep or wake
            if failed is not None or not (handed or action["kind"] in SETTLE_KINDS):
                self._end([run], failed)

    def _wait_if_held(self, action: Mapping[str, Any], run: str, refusal: str, held_by: str) -> None:
        """Raise `Raced` where `refusal` only holds up the start `action` is part of: its run waits, held by `held_by`,
        and the moment is tried again."""
        if action["kind"] in LAUNCH_STEPS and start_requests.held_up(refusal):
            self._hold(run, held_by)
            raise Raced(refusal)

    def _hold(self, run: str, held_by: str | None) -> None:
        """Keep `run` as held up by `held_by`, "" for a launch's step, or with None as held no longer. A `wake` run keeps
        its words here, marked `_WAKE_WORDS`."""
        if held_by is not None:
            self._held_runs[run] = held_by
        elif self._held_runs.pop(run, None) is None:
            return
        start_requests.hold_run(self._bucket, run, held_by)

    def ran(self, name: str, lane: str, field: str, at: float) -> None:
        """Record a run of each rule that reads `field` in `lane`, whose session step the task actor took on `name`."""
        bound = [
            (policy, binding)
            for policy in self._policies_on().policies
            for binding in policy.document["bindings"]
            if any(w.lane == lane and field in tokens(w.fact) for w in policy_of([binding]).watches)
        ]
        if not bound:
            return
        task = self._stream(name)
        for policy, binding in bound:
            rule, policy_name = binding["name"], policy.document["name"]
            run = self._runs.open(
                key=f"watch:{task}:{policy_name}:{rule}:{at}",
                task_id=task,
                policy=policy_name,
                version=policy.version,
                rule=rule,
                kind=binding["action"]["kind"],
                depth=1,
            )
            if run is not None:
                self._end([run], None)

    def owes_start(self, name: str, after: float, released: float | None) -> bool:
        """Whether a run of `name` that a binding `starts` is still to come. Of the moments from `after` on that such a
        binding takes, a move of a machine or the task's release from waiting at `released`, the newest has no later step
        of the machine it starts, and its command has not failed."""
        running = self._policies_on()
        bound = [
            binding
            for policy in running.policies
            for binding in policy.document["bindings"]
            if binding.get("action", {}).get("starts")
        ]
        if not bound:
            return False
        starting = [hook for binding in bound for hook in triggers_of(binding)]
        machines = {hook["machine"] for hook in starting if hook["point"] == "transition"}
        machines |= {binding["action"]["starts"] for binding in bound}
        events = {machine: self._feed.task_events(name, machine).get(machine, []) for machine in machines}
        moments: list[tuple[float, Mapping[str, Any], Mapping[str, Any] | None]] = []
        if released is not None:
            moments.append((released, {"point": "task_change", "field": "waiting", "value": False}, None))
        for machine in {hook["machine"] for hook in starting if hook["point"] == "transition"}:
            source = None
            for event, state, when, _, actor in events.get(machine, ()):
                if (at := when.timestamp()) >= after:
                    moments.append((at, transition(machine, event, source, state or ""), {"actor": actor}))
                source = state
        task = self._row(self._stream(name))
        owed: list[tuple[float, str, str, str]] = []
        for at, hook, data in moments:
            for policy, binding, number in matching(running, hook):
                if starts := binding["action"].get("starts"):
                    reads = running.conditions.reads(number)
                    if running.conditions.holds(number, told(self._facts(reads, task, None, data), reads)):
                        owed.append((at, starts, policy.document["name"], binding["name"]))
        newest = max((at for at, *_ in owed), default=None)
        return any(
            at == newest
            and not any(step[2].timestamp() > at for step in events.get(starts, ()))
            and not self._failed_since(name, policy, rule, at)
            for at, starts, policy, rule in owed
        )

    def _failed_since(self, name: str, policy: str, rule: str, at: float) -> bool:
        terms = (
            Term("taskId", "=", self._stream(name)),
            Term("policy", "=", policy),
            Term("rule", "=", rule),
            Term("outcome", "=", ActionOutcome.FAILED),
            Term("startedOn", ">", datetime.fromtimestamp(at, UTC)),
        )
        return bool(self._runs.page([(term,) for term in terms], None, 1)[1])

    def waiting_starts(self, task: str) -> list[str]:
        """The runs waiting on a start of `task`, but those only their own try or the moment that holds them ends."""
        found = self._runs.waiting_starts(task)
        return [run for run in found if run not in self._trying and not self._held_runs.get(run)]

    def end_starts(self, task: str, failed: str | None = None, note: str | None = None) -> None:
        """End the `waiting_starts` of `task`: as failed with the reason `failed`, else as done with `note`."""
        self._end_start(self.waiting_starts(task), failed, note)

    def close_cut_off(self, resent: Collection[str]) -> set[str]:
        """Fail each run a restart cut off, but a held one and those taken again: on a stop, workspace removal, sleep or
        wake, or on the start of a task in `resent`, which the task actor sends again. Answers each task, by key, with a
        `launch`'s step still held."""
        found = self._runs.waiting_but(resent)
        held = dict(self._held_runs)
        self._end([run for run in found if run not in held], "cut off by a restart")
        check_results.close_cut_off(self._checks)
        return {task for run, task in found.items() if task and held.get(run) == ""}

    def _end(self, runs: Sequence[str], failed: str | None, note: str | None = None) -> None:
        for run in self._runs.close(runs, None if failed is None else failed[:REASON_CAP], note):
            if failed is not None:
                logger.warning("policy %s binding %s: %s failed: %s", run["policy"], run["rule"], run["kind"], failed)
            self._counted.labels(run["policy"], run["rule"], run["kind"], "ok" if failed is None else "failed").inc()
        for run in runs:
            self._hold(run, None)

    def exposition(self) -> str:
        """The actions taken since this process started, one series for each policy, binding, action and outcome."""
        return generate_latest(self.registry).decode()

    def _facts(
        self,
        reads: Sequence[tuple[str, str]],
        task: Mapping[str, Any],
        pull: tuple[str, int] | None,
        event: Mapping[str, Any] | None = None,
    ) -> dict[str, list[Mapping[str, Any]]]:
        """The stored records of each subject `reads` names: the task, its session, workspace, criteria, dependency links
        and milestone, the pull request the hook point names or else those the task delivers, and the `event` that fired
        the hook point."""
        facts: dict[str, list[Mapping[str, Any]]] = {}
        subjects = {subject for subject, _ in reads}
        if "event" in subjects and event is not None:
            facts["event"] = [event]
        if "workspace" in subjects:
            made = self._workspaces.read(task["uuid"]) if task.get("uuid") else None
            facts["workspace"] = [] if made is None else [made]
        if "task" in subjects:
            record = {FIELD_NAMES.get(field, field): value for field, value in task.items()}
            lane = (
                {"status": self._feed.roles.keyed(record["status"])} if "status" in record else {}
            )  # a policy names a state by key
            results = self._task_results(task, _result_fields(reads, "task"))
            facts["task"] = [{**record, **lane, "risk_state": risk_state(task.get("risks")), **results}]
        if "session" in subjects:
            held = self._read_model.machine_task("harness", task["uuid"])
            facts["session"] = [] if held is None else [held]
        if "criterion" in subjects:
            facts["criterion"] = list(task.get("criteria") or ())
        if "dependency_link" in subjects:
            marks = task.get("dependency_kinds") or {}  # only a link an incident parked the task on has one
            facts["dependency_link"] = [
                {"task": on, "kind": PLAIN_KIND, **marks.get(on, {})} for on in task.get("dependencies") or ()
            ]
        if "milestone" in subjects:
            key = task.get("milestone")
            held = self._milestone(key) if key and self._milestone else None
            facts["milestone"] = [] if held is None else [held]
        if "pull_request" in subjects:
            listed = ("pull_request", "paths") in reads
            results = _result_fields(reads, "pull_request")
            facts["pull_request"] = [  # a policy names a pull request's fields as its card does, and its `paths`
                {**record, **card(record, pull_url(self._feed.changes, record["repo"], record["number"]))}
                | ({"paths": self._state.changed_paths(dict(record))} if listed and self._state else {})
                | self._results(task, record, results)
                for record in self._pulls_of(task, pull)
            ]
        return facts

    def _results(
        self, task: Mapping[str, Any], pull: Mapping[str, Any], fields: Sequence[str]
    ) -> dict[str, str | None]:
        """The verdict that counts on `pull` of each result `fields` names."""
        if not (uuid := task.get("uuid")):
            return {}
        return {
            field: self._checks.current_of(uuid, pull["repo"], pull["number"], field.removeprefix(RESULT_FIELD))
            for field in fields
        }

    def _task_results(self, task: Mapping[str, Any], fields: Sequence[str]) -> dict[str, str | None]:
        """The verdict of each result `fields` names over the pull requests `task` delivers, as `_overall` reads them.
        A closed one is left out while another is not closed."""
        if not (fields and (uuid := task.get("uuid"))):
            return {}
        keys = self._delivered(uuid)
        stored = self._pulls.cited(keys)  # one the store does not hold is not closed, and holds no result
        counted = [key for key in keys if stored.get(key, {}).get("state") != "CLOSED"] or keys
        return {
            field: _overall([self._checks.current_of(uuid, *key, field.removeprefix(RESULT_FIELD)) for key in counted])
            for field in fields
        }

    def _delivered(self, uuid: str) -> list[tuple[str, int]]:
        """The (repository, number) of each pull request the task `uuid` delivers."""
        keys = [self._pull_of(each.ref) for each in self._links.of(uuid, TaskLinkRole.DELIVERS)]
        return [key for key in keys if key]

    def _pulls_of(self, task: Mapping[str, Any], pull: tuple[str, int] | None) -> list[Mapping[str, Any]]:
        """The stored pull request the hook point names, else those `task` delivers."""
        keys = [pull] if pull else self._delivered(task["uuid"])
        return list(self._pulls.cited(keys).values())

    @staticmethod
    def _pull_of(ref: str) -> tuple[str, int] | None:
        """The (repository, number) a `change:github:owner/name:7` link names."""
        parts = ref.split(":")
        return (parts[2], int(parts[3])) if parts[:2] == ["change", "github"] else None

    def _act(
        self,
        action: Mapping[str, Any],
        task: Mapping[str, Any],
        event_id: str,
        pull: tuple[str, int] | None,
        meeting: Sequence[Mapping[str, Any]] | None,
        left: dict[str, str],
        starts: Callable[[str, str, str], None],
        moves: Callable[[str, str, str, str, bool, Said], bool],
        by: str,
    ) -> str | None:
        """Run `action` on `task`, `by` the policy and binding; why it failed, or None."""
        match action["kind"]:
            case "run_command":
                return self._command(action, task, pull)
            case "make_workspace" | "remove_workspace":
                # a rule outside a launch has no account picked: the task's latest route is where its sessions run
                held = self._held(task.get("uuid") or "")
                latest = held[-1] if held else HeldSession(None, ())
                return self._workspace(action["kind"], task, latest.route, latest.account)
            case "create_task":
                return self._file(action, task["id"], by)
            case "add_criterion":
                return self._edit(task["id"], {ADD_CRITERION: action})
            case "set_task_field":
                if action["field"] == "status":
                    return "a status changes only by posting an event"
                return self._edit(task["id"], {action["field"]: action.get("value")})
            case "post_event":
                return self._post(action, task, event_id, left, moves)
            case "post_pull_request_status" | "close_pull_requests":
                return self._on_pulls(action, self._pulls_of(task, pull), task.get("archive_reason", ""))
            case "merge_pull_requests":
                pulls = self._pulls_of(task, pull) if meeting is None else meeting
                return self._on_pulls(action, pulls, task.get("archive_reason", ""))
            case "launch" | "send_message" | "freeze" | "thaw" | "stop":
                return self._session(action, task, starts)
            case "sleep" | "wake":  # `_sleep_and_wake` carries it out
                return None if task.get("uuid") else "the moment has no task"
        return f"no {action['kind']} action yet"

    def _reopened(self, hook: Mapping[str, Any], task: Mapping[str, Any]) -> bool:
        """Whether `hook` is a session's end while the task's holder runs, as after the actor closes a stopped session
        and reopens it: a start would only send that session a line it was not reopened for."""
        if (hook.get("machine"), hook.get("event")) != ("harness", "SESSION_ENDED"):
            return False
        holder = str(task.get("assignee") or "")
        return bool(holder and self._sessions and self._sessions.running(holder))

    def _file(self, action: Mapping[str, Any], milestone: str, by: str) -> str | None:
        """File the task `action` names into `milestone`, the moment's run, as created `by`; in Waiting when it has
        Start Criteria."""
        if self._create is None or self._milestone is None:
            return "the board takes no create"
        if (held := self._milestone(milestone)) is None:
            return f"no milestone {milestone}"
        if self._filed(milestone, by):  # a moment handed again after a crash before its ack
            return None
        title = str(held.get("title") or "")

        def filled(text: str) -> str:
            return text.replace("{milestone}", milestone).replace("{milestone_title}", title)

        fields = (("type", "type"), ("task_kind", "kind"), ("size", "size"))
        details: dict[str, Any] = {field: action[key] for key, field in fields if action.get(key)}
        details["labels"] = [filled(label) for label in action.get("labels") or ()]
        details |= {"milestone": milestone, "created_by": by, "description": filled(action.get("description") or "")}
        if criteria := [{**each, "subject": filled(each["subject"])} for each in action.get("start_criteria") or ()]:
            if (waiting := self._feed.roles.waiting) is None:
                return "the board has no Waiting lane"
            details |= {"startCriteria": criteria, "status": waiting}
        written = self._create(filled(action["title"]), details, actor=TASK_ACTOR)
        return None if written.ok else written.output

    def _filed(self, milestone: str, by: str) -> bool:
        with self._log.engine.connect() as db:
            return rows.filed(db, milestone, by)

    def _on_pulls(self, action: Mapping[str, Any], pulls: Sequence[Mapping[str, Any]], reason: str) -> str | None:
        """Make the forge call `action` names for each open pull request of `pulls`, a merge for each
        not a draft; why any was refused, or None."""
        if self._forge is None:
            return "no forge is configured"
        failed = []
        for record in pulls:
            draft = record["verdict"]["draft"]
            ready = action["kind"] != "merge_pull_requests" or not draft  # a draft cannot merge
            if record["state"] != "OPEN" or not ready or (action.get("drafts_only") and not draft):
                continue
            repo, number = record["repo"], record["number"]
            try:
                match action["kind"]:
                    case "post_pull_request_status":
                        head = record["verdict"]["head"]  # empty until a push names it, when the forge may hold one
                        if not head and self._state is not None:
                            head = self._state.version(dict(record))[0]
                        self._forge.post_status(
                            repo, head, action["context"], action["state"], action.get("description")
                        )
                    case "close_pull_requests":
                        self._forge.close_pull_request(repo, number, _commented(action.get("comment"), reason))
                    case "merge_pull_requests":
                        self._forge.merge_pull_request(repo, number, record["verdict"]["head"])
            except OSError as exc:
                failed.append(f"{repo}#{number}: {exc}")
        return "; ".join(failed)[:REASON_CAP] or None

    def turn_away(self, task: str, session: str, *, taken: bool) -> bool:
        """Settle `session`, whose dispatch for `task` was refused; `taken` is whether another session held the task. One
        the board started that never held it is closed unless its row records an ended turn or the operator wrote in it;
        one left running keeps its row as it is, and any other's row is ended. False when it did not stop, so it is still
        to be turned away."""
        engine = self._log.engine
        rows = session_tasks.listed(engine, task)  # oldest binding first
        row = next((each for each in rows if session in (each.session, each.runs)), None)
        holder = self._feed.recorded_assignee(task)
        if row is None or holder in (row.session, row.runs):  # it has taken the task since
            return True
        if (host := self._sessions) and row.terminal and not _name_passed_on(rows, row, holder):
            if (taken or _born_ended(engine, row.session)) and not row.settled_on:
                if _operator_wrote(host, row):
                    return True
                try:
                    host.stop(row.runs)
                except SessionRefused as exc:
                    logger.warning("%s turned session %s away, which did not stop: %s", task, session, exc)
                    return False
            elif host.running(row.runs):
                return True
        session_tasks.released(engine, task, session)
        return True

    def _unstopped(self, host: SessionHost, uuid: str) -> list[session_tasks.Listed]:
        """The sessions of the task `uuid` a stop has still to reach: each whose row tells no end, then each the board
        started that runs although its row says it ended. A terminal name is asked once, of the session last at it, and
        not while an open session has it."""
        rows = session_tasks.listed(self._log.engine, uuid)
        named = [row for row in rows if row.terminal]
        taken_over = {(row.account, row.terminal) for row in named if session_tasks.is_open(row)}
        never = datetime.min.replace(tzinfo=UTC)
        last = {
            (row.account, row.terminal): row
            for row in sorted(named, key=lambda row: row.ended_on or row.bound_on or never)
        }
        return [row for row in rows if row.state != SessionState.ENDED] + [
            row
            for name, row in last.items()
            if row.state == SessionState.ENDED and name not in taken_over and host.running(row.runs)
        ]

    def _session(
        self, action: Mapping[str, Any], task: Mapping[str, Any], starts: Callable[[str, str, str], None]
    ) -> str | None:
        """Ask the session host what `action` names; why it refused, or None. A launch messages a live holder and otherwise
        hands the task, its prompt and the dead holder to `starts`, which waits for room, starts and pins."""
        host, name = self._sessions, task["id"]
        if host is None:
            return "no session host is configured"
        holder = str(task.get("assignee") or "")
        try:
            match action["kind"]:
                case "send_message":
                    if not holder:
                        return "the task has no session to message"
                    host.message(holder, action["text"])
                case "freeze":
                    host.pause(name, holder)
                case "thaw":
                    host.resume(name)
                case "stop":  # by the stored link
                    if not (uuid := task.get("uuid")):
                        return "the moment has no task"
                    refusals: list[str] = []
                    for each in self._unstopped(host, uuid):  # one that refuses leaves the others to be stopped
                        try:
                            host.stop(each.runs)
                        except SessionRefused as exc:
                            refusals.append(str(exc))
                    if refusals:
                        raise SessionRefused("; ".join(refusals))
                case _:
                    verb = action.get("prompt") or "Start"
                    if holder and host.running(holder):
                        host.message(holder, f"{verb} {name}")
                    elif holder and not host.can_watch(holder):
                        return f"{holder} cannot be watched, so it is not replaced"
                    else:
                        starts(name, verb, holder)
        except SessionRefused as exc:
            return str(exc)[:REASON_CAP]
        return None

    def _workspace(
        self,
        kind: str,
        task: Mapping[str, Any],
        route: Multiplexer | None = None,
        account: tuple[str, str] | None = None,
    ) -> str | None:
        if not (uuid := task.get("uuid")):
            return "the moment has no task"
        if kind == "make_workspace":
            return self._workspaces.make(uuid, task["id"], str(task.get("title") or ""), route, account)
        if self._working(uuid):
            return f"a session of {task['id']} is working, so its workspace is kept"
        ended = bool(self._feed.finished([task["id"]]))
        return self._workspaces.remove(uuid, task["id"], ended=ended, sessions=self._held(uuid))

    def _command(self, action: Mapping[str, Any], task: Mapping[str, Any], pull: tuple[str, int] | None) -> str | None:
        """Run the action's command, keeping what it prints where it names a `result`; why it failed, or None."""
        command, ran = action["command"], partial(self._printed, task=task)
        if not (name := action.get("result")):
            return ran(command)[0]
        if not (uuid := task.get("uuid")):
            return "the moment has no task"
        named = self._pulls_of(task, pull) if pull else []
        # the command is told the task alone, so it may judge any of its pull requests, not only the one the hook names
        return check_results.judge(self._checks, uuid, name, [*self._pulls_of(task, None), *named], command, ran)

    def _printed(self, command: Sequence[str], task: Mapping[str, Any]) -> tuple[str | None, str]:
        """Run `command` through the adapter of the account of the task's newest session that records one, else on this
        machine, and answer why it failed, or None, with its stdout. A session opened through an adapter its account no
        longer has fails it."""
        bound = session_tasks.listed(self._log.engine, uuid) if (uuid := task.get("uuid")) else []
        newest = next((row for row in reversed(bound) if row.account), None)
        route = self._adapters.get((newest.harness, newest.account)) if newest else None
        if newest and newest.terminal and not route:
            return f"no adapter reaches the {newest.harness} account {newest.account}", ""
        run = route_run(route, project_on(route, self._cwd)) if route else command_run(self._cwd)
        return run([part.replace("{id}", task["id"]) for part in command])

    def _edit(self, task: str, changes: Mapping[str, Any]) -> str | None:
        if self._editor is None:
            return "the board takes no edit"
        written: Written = self._editor(task, changes, "", actor=TASK_ACTOR)
        return None if written.ok else written.output

    def _post(
        self,
        action: Mapping[str, Any],
        task: Mapping[str, Any],
        event_id: str,
        left: dict[str, str],
        moves: Callable[[str, str, str, str, bool, Said], bool],
    ) -> str | None:
        """Post `action`'s event for `task`: the board moves the task along the edge, another machine takes it from its
        writer. A state with no edge for the event is left as it is."""
        machine, event = action["machine"], action["event"]
        drawn = self._machines.get(machine)
        if drawn is None:
            return f"no machine {machine}"
        if machine == BOARD:
            state = self._feed.roles.keyed(self._row(task["uuid"])["state"])  # an earlier binding may have moved it
        elif machine in left:
            state = left[machine]
        elif held := self._read_model.machine_task(machine, task["uuid"]):
            state = held["state"]
        else:
            state = next(each["id"] for each in drawn["states"] if each["initial"])
        target = next(
            (to for (source, to), named in edges_of(drawn).items() if source == state and event in named), None
        )
        if target is None:
            return f"{machine} has no {event} edge from {state}"
        if machine == BOARD:
            moved = moves(task["id"], state, target, event, action.get("wake_holder", True), _said(action, task))
            return None if moved else "the task actor did not write the move"
        posted = events.publish(
            machine,
            event,
            actor=TASK_ACTOR,
            task=task["id"],
            event_id=event_id,
            data={"depth": chain_depth()},
            log=self._log,
        )
        if posted is None:
            return "the log refused the event"
        left[machine] = target
        return None


def _pull_of_run(move: Mapping[str, Any]) -> tuple[str, int] | None:
    """The pull request a machine run names, as (repository, number)."""
    return (run[1], int(run[2])) if (run := _PULL_RUN.fullmatch(move.get("run") or "")) else None
