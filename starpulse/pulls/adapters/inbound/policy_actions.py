"""What the task actor does for a moment a policy binds to: the bindings of the policies that are on that it matches, and
the actions they name, each counted on `/metrics` as `starpulse_policy_actions_total`.

A moment arrives as an entry the engine raised (`event_log.moments`): a task Event or a machine's move. The task's facts
are read from its row as it stands when the action runs, so no History is read. Each action is kept as a run
(`event_log.store.action_runs`): a failed one raises the task's `failed_action` moment and is never taken again. The
moment is acked after its actions, so one cut short by a crash is handed again, and only an action with no ended run is
taken. Every write is made as the task actor.

The built-in starter opens a session the same way (`launch`): the facts of the launch are recorded one by one, and the
rules on them make the workspace and launch.
"""

import json
import logging
import re
import threading
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any, NamedTuple
from uuid import uuid4

from _starpulse_machines import Conditions
from prometheus_client import Counter, generate_latest
from sqlalchemy import select

from starpulse.board.adapters.milestone_machine import TASKLESS
from starpulse.board.adapters.task_links import TaskLinks
from starpulse.board.model.acceptance import ADD_CRITERION
from starpulse.board.model.bindings import policy_of
from starpulse.board.model.board_feed import BoardFeed
from starpulse.board.model.markdown import ARCHIVED_PREFIX, attention_ask
from starpulse.board.model.task_fields import FIELD_NAMES
from starpulse.board.model.writes import TASK_ACTOR, Raced, Written, chain_depth, chained, locked
from starpulse.contracts.events.adapter_records import StartFailedError
from starpulse.contracts.pulls.pull_urls import pull_url
from starpulse.event_log import changes, events, moments, series, session_tasks
from starpulse.event_log.event_log import Entry, EventLog
from starpulse.event_log.readmodel import rows, task_uuid
from starpulse.event_log.readmodel.queries import PLAIN_KIND
from starpulse.event_log.readmodel.read_model import ReadModel
from starpulse.event_log.store.action_runs import SETTLE_KINDS, ActionRuns
from starpulse.event_log.store.policy_registry import PolicyRegistry, PolicyVersion, kept
from starpulse.event_log.store.workspaces import WorkspaceRecords
from starpulse.harness.model.harness import LAUNCH
from starpulse.pulls.adapters.outbound.pulls import PullStore
from starpulse.pulls.model.hooks import BOARD, TEARDOWN, Said, edges_of, matches, task_hooks, transition
from starpulse.pulls.model.verdict import card
from starpulse.pulls.ports.forge import Forge, ForgeState
from starpulse.sessions.ports.session import SessionHost, SessionRefused
from starpulse.sessions.workspace import (
    NO_WORKSPACE,
    REASON_CAP,
    Workspaces,
    WorkspaceSettings,
    command_run,
)

__all__ = [
    "ACTIONS_METRIC",
    "EARLY_ENDS_METRIC",
    "MAX_CHAIN",
    "SKIPPED_METRIC",
    "Moment",
    "PolicyActions",
]

logger = logging.getLogger(__name__)

ACTIONS_METRIC = "starpulse_policy_actions_total"
SKIPPED_METRIC = "starpulse_policy_actions_skipped_total"
EARLY_ENDS_METRIC = "starpulse_ends_before_settle_total"
#: How many policy actions may follow one another from a moment no policy action caused; a moment this deep acts on nothing.
MAX_CHAIN = 3
#: The facts a launch records, in order, as (event, from, to) of the launch machine.
_LAUNCH_FACTS = (
    ("START_ASKED", "idle", "asked"),
    ("ROOM_FOUND", "asked", "admitted"),
    ("WORKSPACE_READY", "admitted", "ready"),
)
#: The actions `launch` carries out itself on those facts, which the facts' own moments leave to it.
_LAUNCH_STEPS = ("make_workspace", "launch")

#: A moment's task as its row stands, the hook points it raises and the pull request it names.
Moment = tuple[dict[str, Any], list[dict[str, Any]], tuple[str, int] | None]

#: The actions that write the board, whose failure naming a locked database is the store's: held up, not failed.
_BOARD_WRITES = ("set_task_field", "add_criterion", "create_task")


def _said(action: Mapping[str, Any], task: Mapping[str, Any]) -> Said:
    """What `action` says of `task`, each `{task}` its key and each `{reason}` the failed action's reason."""

    def filled(text: str) -> str:
        return text.replace("{task}", task["id"]).replace("{reason}", task.get("failure_reason", ""))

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


class _Running(NamedTuple):
    """The governing policies that are on, with each action binding's condition compiled, numbered by (policy, binding)."""

    policies: list[PolicyVersion]
    conditions: Conditions
    numbers: dict[tuple[str, str], int]
    wakes: bool  # a binding sleeps or wakes, so the policies alone do both


def _compiled(policies: list[PolicyVersion]) -> _Running:
    conditions, numbers, wakes = Conditions(), {}, False
    for policy in policies:
        name = policy.document["name"]
        for binding in policy.document["bindings"]:
            if "action" not in binding:
                continue
            wakes = wakes or binding["action"]["kind"] in SETTLE_KINDS
            try:  # a binding with no condition is an empty group, which holds
                numbers[name, binding["name"]] = conditions.add(json.dumps(binding.get("condition") or {"all": []}))
            except ValueError as error:
                logger.warning(
                    "policy %s binding %s never runs, its condition does not compile: %s", name, binding["name"], error
                )
    return _Running(policies, conditions, numbers, wakes)


def _told(facts: Mapping[str, Sequence[Mapping[str, Any]]], reads: Sequence[tuple[str, str]]) -> str:
    """`facts` as a condition takes them: of each subject's records, the fields `reads` names."""
    return json.dumps(
        {
            subject: [{field: record.get(field) for named, field in reads if named == subject} for record in records]
            for subject, records in facts.items()
        },
        default=str,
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


class PolicyActions:
    def __init__(
        self,
        log: EventLog,
        feed: BoardFeed,
        edit: Callable[..., Written] | None,
        *,
        machines: Mapping[str, Mapping[str, Any]],
        pulls: PullStore | None = None,
        state: ForgeState | None = None,
        cwd: Path | None = None,
        forge: Forge | None = None,
        sessions: SessionHost | None = None,
        create: Callable[..., Written] | None = None,
        milestone: Callable[[str], Mapping[str, Any] | None] | None = None,
        workspace: WorkspaceSettings = NO_WORKSPACE,
        decides_starts: bool = False,
    ) -> None:
        self._log = log
        self._feed = feed
        self._editor = edit
        self._machines = machines
        self._read_model = ReadModel(log.engine)
        self._pulls = pulls if pulls is not None else PullStore(log.engine)
        self._state = state
        self._ran = command_run(cwd)
        self._forge = forge
        self._sessions = sessions
        self._create = create
        self._milestone = milestone
        self._links = TaskLinks(log.engine)
        self._policies = PolicyRegistry(log.engine)
        self._runs = ActionRuns(log.engine)
        project = (cwd or Path.cwd()).resolve()
        self._workspaces = Workspaces(WorkspaceRecords(log.engine), workspace, project)
        self._revision = kept(log)
        self._on_lock = threading.Lock()
        self._on: tuple[tuple[Any, ...], _Running] | None = None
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
        self.decides_starts = decides_starts  # whether `launch` makes the board's starts, so each waits for room

    def launch(self, task: str, start: Callable[[], str]) -> str:
        """Start `task`'s session by `start` as the rules say: record the launch's facts in order and run each
        `make_workspace` or `launch` rule bound to one, `WORKSPACE_READY` only once a workspace rule ran.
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
                if kind not in _LAUNCH_STEPS:
                    continue
                run = self._open_start(row, policy, version, binding)
                try:
                    started = start() if kind == "launch" else ""
                    failed = None if kind == "launch" else self._workspace(kind, row)
                except Exception as error:
                    self._end([run], str(error))
                    raise
                self._end([run], failed)
                if kind == "launch":
                    return started
                if failed is not None:
                    self._fact("WORKSPACE_FAILED", task, reason=failed)
                    raise StartFailedError(f"the workspace of {task} was not made: {failed}")
                made = True
        raise StartFailedError(f"no rule of the policy launches a session for {task}")

    def _fact(self, event: str, task: str, **data: str) -> None:
        events.publish(LAUNCH.name, event, actor=TASK_ACTOR, task=task, data=data or None, log=self._log)

    def _open_start(self, row: Mapping[str, Any], policy: str, version: str, binding: Mapping[str, Any]) -> str:
        run = self._runs.open(
            key=f"start:{uuid4().hex}",
            task_id=row.get("uuid"),
            policy=policy,
            version=version,
            rule=binding["name"],
            kind=binding["action"]["kind"],
            depth=chain_depth() + 1,
        )
        assert run is not None  # a fresh key has no ended run
        return run

    def _bound(self, hook: Mapping[str, Any], task: Mapping[str, Any]) -> Iterator[tuple[str, str, Mapping[str, Any]]]:
        """Each action binding on `hook` whose condition holds for `task`, with its policy's name and version."""
        running = self._policies_on()
        for policy, binding, number in self._matching(running, hook):
            reads = running.conditions.reads(number)
            if running.conditions.holds(number, _told(self._facts(reads, task, None), reads)):
                yield policy.document["name"], policy.version, binding

    @staticmethod
    def _matching(running: _Running, hook: Mapping[str, Any]) -> Iterator[tuple[PolicyVersion, dict[str, Any], int]]:
        """Each binding on `hook` whose condition compiled, with its policy and its condition's number."""
        for policy in running.policies:
            for binding in policy.document["bindings"]:
                if not matches(binding["hook"], hook):
                    continue
                if (number := running.numbers.get((policy.document["name"], binding["name"]))) is not None:
                    yield policy, binding, number

    def run(
        self,
        entry: Entry,
        moment: Moment,
        starts: Callable[[str, str, str], None],
        moves: Callable[[str, str, str, str, bool, Said], bool],
        wakes: Callable[[str, Callable[[], None]], None],
    ) -> None:
        """Carry out the actions of the bindings the moment `entry`, resolved to `moment`, matches; `starts` is how a
        start is handed on, `moves` how a board event moves a task: (task, from state, to state, event, wake, said), and
        `wakes` how a task's kept session is woken: (task, what ends the wake)."""
        running = self._policies_on()
        task, raised, pull = moment
        if not running.policies:
            self._sleep_and_wake(task, starts, wakes)
            return
        depth = int(entry.fields.get("depth") or 0)  # the policy actions that led to this moment
        for index, hook in enumerate(raised):
            source = f"{entry.event_id}:{index}" if entry.stream == moments.STREAM else entry.event_id
            self._raise(source, hook, task, running, pull, starts, moves, depth)
        self._tear_down(task, running, starts, moves)
        self._sleep_and_wake(task, starts, wakes)

    def wakes_by_rule(self) -> bool:
        """Whether a running policy sleeps or wakes a session, so the actor makes no release wake of its own."""
        return self._policies_on().wakes

    def _sleep_and_wake(
        self,
        task: Mapping[str, Any],
        starts: Callable[[str, str, str], None],
        wakes: Callable[[str, Callable[[], None]], None],
    ) -> None:
        """Carry out `task`'s waiting `sleep` and `wake` runs. A sleep stops the task's sessions once none is working, and
        a wake waits for that stop."""
        if not (uuid := task.get("uuid")) or not (runs := self._runs.waiting(uuid, *SETTLE_KINDS)):
            return
        if sleeps := runs.get("sleep"):
            if self._working(uuid):
                return
            self._end(sleeps, self._session({"kind": "stop"}, task, starts))
        if due := [run for run in runs.get("wake", []) if run not in self._waking]:
            wakes(task["id"], lambda: self._end(due, None))
            self._waking.update(due)

    def _tear_down(
        self,
        task: Mapping[str, Any],
        running: _Running,
        starts: Callable[[str, str, str], None],
        moves: Callable[[str, str, str, str, bool, Said], bool],
    ) -> None:
        """Raise `TEARDOWN` for a moment's task that has ended with no session working, or count its end as early. The
        end and the settle each raise a moment, so the second one finds both; the run's key names the end, so each rule
        acts once on it. An end is no step of a chain, so `MAX_CHAIN` never drops its teardown."""
        if not _ended(task) or not (uuid := task.get("uuid")):
            return
        task = {**task, **self._row(uuid)}  # a binding of this moment may have reopened it
        if not (ended := _ended(task)):
            return
        key = f"teardown:{uuid}:{ended}"
        if not self._working(uuid):
            self._raise(key, TEARDOWN, task, running, None, starts, moves, 0)
        elif key not in self._ends_seen:  # a session that wakes on an end already seen is not early
            self._early_ends.inc()
        self._ends_seen.add(key)

    def _working(self, uuid: str) -> bool:
        """Whether a session of the task `uuid` has not settled."""
        return any(each.state == "working" for each in session_tasks.listed(self._log.engine, uuid))

    def _policies_on(self) -> _Running:
        """The governing policies that are on, read from the store again only after a policy write: each moment of every
        task asks, and a moment no policy binds to is most of them."""
        with self._on_lock:
            version = self._revision()
            if self._on is None or self._on[0] != version:
                self._on = (version, _compiled(self._policies.running_policies()))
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
        moved = [transition(fields["machine"], fields["event"], fields["from"], fields["to"])]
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
        running: _Running,
        pull: tuple[str, int] | None,
        starts: Callable[[str, str, str], None],
        moves: Callable[[str, str, str, str, bool, Said], bool],
        depth: int,
    ) -> None:
        conditions = running.conditions
        left: dict[str, str] = {}  # the state each machine's own post left it in: its read model folds the post later
        asked: set[tuple[str, int]] = set()  # the pull requests this moment has asked a merge of
        for policy, binding, number in self._matching(running, hook):
            name = policy.document["name"]
            reads = conditions.reads(number)
            facts = self._facts(reads, task, pull)
            if not conditions.holds(number, _told(facts, reads)):
                continue
            action = binding["action"]
            settles = action["kind"] in SETTLE_KINDS
            if depth >= MAX_CHAIN and not settles:  # a sleep or wake writes nothing, so it extends no chain
                self._skipped.labels(name, binding["name"]).inc()
                continue
            if hook.get("machine") == LAUNCH.name and action["kind"] in _LAUNCH_STEPS and hook.get("to") != "failed":
                continue
            if action["kind"] == "launch" and self._reopened(hook, task):
                continue
            # a task delivers many pull requests: a merge takes only those the condition holds for, each alone
            meeting = None
            if any(subject == "pull_request" for subject, _ in reads):
                meeting = [
                    record
                    for record in facts["pull_request"]
                    if conditions.holds(number, _told({**facts, "pull_request": [record]}, reads))
                ]
            if action["kind"] == "merge_pull_requests" and meeting is not None:
                meeting = [record for record in meeting if (record["repo"], record["number"]) not in asked]
                asked.update((record["repo"], record["number"]) for record in meeting)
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
            handed: list[tuple[str, str, str]] = []

            def start(*ask: str, handed: list = handed) -> None:
                handed.append(ask)
                starts(*ask)

            by = f"policy:{name}/{binding['name']}"
            try:
                with chained(depth + 1):  # what the action writes is a moment one action deeper
                    failed = self._act(action, task, event_id, pull, meeting, left, start, moves, by)
            except Exception as error:
                if not (isinstance(error, Raced) or locked(str(error))):  # held up, it waits and is taken again
                    self._end([run], str(error))
                raise
            if failed is not None and action["kind"] in _BOARD_WRITES and locked(failed):
                raise Raced(failed)
            # the start a run handed on ends it (`end_starts`), and `_sleep_and_wake` ends a sleep or wake
            if failed is not None or not (handed or settles):
                self._end([run], failed)

    def ran(self, name: str, lane: str, fact: str, at: float) -> None:
        """Record a run of each rule that watches `fact` in `lane`, whose session step the task actor took on `name`."""
        hook = {"point": "condition", "lane": lane, "fact": fact}
        bound = [
            (policy, binding)
            for policy in self._policies_on().policies
            for binding in policy.document["bindings"]
            if matches(binding["hook"], hook) and policy_of([binding]).watches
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

    def end_starts(self, task: str, failed: str | None = None, note: str | None = None) -> None:
        """End the runs waiting on a start of `task`: as failed with the reason `failed`, else as done with `note`."""
        self._end(self._runs.waiting_starts(task), failed, note)

    def close_cut_off(self, resent: Collection[str]) -> None:
        """Fail each run a restart cut off: every one still waiting but those on the start of a task in `resent`, which
        the task actor sends again."""
        self._end(self._runs.waiting_but(resent), "cut off by a restart")

    def _end(self, runs: Sequence[str], failed: str | None, note: str | None = None) -> None:
        for run in self._runs.close(runs, None if failed is None else failed[:REASON_CAP], note):
            if failed is not None:
                logger.warning("policy %s binding %s: %s failed: %s", run["policy"], run["rule"], run["kind"], failed)
            self._counted.labels(run["policy"], run["rule"], run["kind"], "ok" if failed is None else "failed").inc()

    def exposition(self) -> str:
        """The actions taken since this process started, one series for each policy, binding, action and outcome."""
        return generate_latest(self.registry).decode()

    def _facts(
        self, reads: Sequence[tuple[str, str]], task: Mapping[str, Any], pull: tuple[str, int] | None
    ) -> dict[str, list[Mapping[str, Any]]]:
        """The stored records of each subject `reads` names: the task, its session, workspace, criteria, dependency links
        and milestone, and the pull request the hook point names or else those the task delivers."""
        facts: dict[str, list[Mapping[str, Any]]] = {}
        subjects = {subject for subject, _ in reads}
        if "workspace" in subjects:
            made = self._workspaces.read(task["uuid"]) if task.get("uuid") else None
            facts["workspace"] = [] if made is None else [made]
        if "task" in subjects:
            record = {FIELD_NAMES.get(field, field): value for field, value in task.items()}
            lane = (
                {"status": self._feed.roles.keyed(record["status"])} if "status" in record else {}
            )  # a policy names a state by key
            facts["task"] = [{**record, **lane}]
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
            facts["pull_request"] = [  # a policy names a pull request's fields as its card does, and its `paths`
                {**record, **card(record, pull_url(self._feed.changes, record["repo"], record["number"]))}
                | ({"paths": self._state.changed_paths(dict(record))} if listed and self._state else {})
                for record in self._pulls_of(task, pull)
            ]
        return facts

    def _pulls_of(self, task: Mapping[str, Any], pull: tuple[str, int] | None) -> list[Mapping[str, Any]]:
        """The stored pull request the hook point names, else those `task` delivers."""
        keys = [pull] if pull else [self._pull_of(each.ref) for each in self._links.of(task["uuid"], "delivers")]
        return list(self._pulls.cited([key for key in keys if key]).values())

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
                return self._command(action["command"], task["id"])
            case "make_workspace" | "remove_workspace":
                return self._workspace(action["kind"], task)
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
                case "stop":  # by the stored link: each row of the task not ended
                    if not (uuid := task.get("uuid")):
                        return "the moment has no task"
                    for each in session_tasks.listed(self._log.engine, uuid):
                        if each.state != "ended":
                            host.stop(each.runs)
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

    def _workspace(self, kind: str, task: Mapping[str, Any]) -> str | None:
        if not (uuid := task.get("uuid")):
            return "the moment has no task"
        if kind == "make_workspace":
            return self._workspaces.make(uuid, task["id"], str(task.get("title") or ""))
        if self._working(uuid):
            return f"a session of {task['id']} is working, so its workspace is kept"
        return self._workspaces.remove(uuid, task["id"], ended=bool(self._feed.finished([task["id"]])))

    def _command(self, command: Sequence[str], task: str) -> str | None:
        return self._ran([part.replace("{id}", task) for part in command])[0]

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
