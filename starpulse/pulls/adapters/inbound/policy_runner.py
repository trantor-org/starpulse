"""Raise each moment once from the stored logs and run the bindings of the policies that are on.

A task Event is read from its History and a machine's move from the `machine:moves` stream, each past the runner's own
checkpoint, which starts at the head: nothing before the first run is raised. Every action run is recorded, and one
already recorded for a raise is not run again.
"""

import re
import subprocess
import threading
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from sqlalchemy import select

from starpulse.board.adapters.task_history import ARCHIVED_PREFIX, FIELD_NAMES
from starpulse.board.adapters.task_links import TaskLinks
from starpulse.board.model.board_feed import BoardFeed
from starpulse.board.model.seam import POLICY_RUNNER, TaskEditor, Written, moved_by
from starpulse.event_log import events
from starpulse.event_log.checkpoints import Checkpoints
from starpulse.event_log.event_log import Entry, EventLog
from starpulse.event_log.readmodel import task_uuid
from starpulse.event_log.readmodel.fold import replay
from starpulse.event_log.readmodel.read_model import ReadModel
from starpulse.event_log.store import EventStore, StoredEvent
from starpulse.event_log.store.action_runs import ActionRun, ActionRuns
from starpulse.event_log.store.policy_registry import PolicyRegistry, PolicyVersion
from starpulse.event_log.wake import StopEvent
from starpulse.github.ports.forge import Forge
from starpulse.machine_engine.model.board_lanes import lane_id
from starpulse.pulls.adapters.outbound.pulls import PullStore
from starpulse.pulls.model.hooks import (
    BOARD,
    edges_of,
    holds,
    matches,
    task_hooks,
    transition,
)
from starpulse.sessions.ports.session import SessionHost, SessionRefused

__all__ = ["PolicyRunner"]

_TASKS = "policy-runner:task"
_MOVES = "policy-runner:moves"
#: How long a binding's command may run.
_COMMAND_S = 60.0
#: How much of a failed command's output a recorded reason keeps.
_REASON_CAP = 2000


def _archive_reason(history: Sequence[StoredEvent], archived: StoredEvent) -> str:
    """The reason the `archived` Event records: the comment written just before it, empty when it gave none."""
    before = [each for each in history if each.version < archived.version]
    last = before[-1] if before else None
    text = str(last.payload.get("text", "")) if last and last.type == "CommentAdded" else ""
    return text.removeprefix(ARCHIVED_PREFIX).strip() if text.startswith(ARCHIVED_PREFIX) else ""


def _commented(comment: str | None, reason: str) -> str | None:
    """`comment` with each `{reason}` the archive reason, or "no reason given" when it gave none."""
    return comment and comment.replace("{reason}", reason or "no reason given")


#: A machine run that names a pull request.
_PULL_RUN = re.compile(r"([^\s#]+/[^\s#]+)#(\d+)")


class PolicyRunner:
    def __init__(
        self,
        log: EventLog,
        feed: BoardFeed,
        edit: TaskEditor | None,
        *,
        machines: Mapping[str, Mapping[str, Any]],
        pulls: PullStore | None = None,
        cwd: Path | None = None,
        forge: Forge | None = None,
        sessions: SessionHost | None = None,
        starts: Callable[[str, str, str], None] | None = None,
    ) -> None:
        self._sessions = sessions
        self._starts = starts
        self._log = log
        self._feed = feed
        self._editor = edit
        self._machines = machines
        self._read_model = ReadModel(log.engine)
        self._pulls = pulls if pulls is not None else PullStore(log.engine)
        self._cwd = cwd
        self._forge = forge
        self._events = EventStore(log.engine)
        self._checkpoints = Checkpoints(log.engine)
        self._links = TaskLinks(log.engine)
        self._policies = PolicyRegistry(log.engine)
        self._runs = ActionRuns(log.engine)

    def follow(self, stop: StopEvent) -> threading.Thread:
        """Raise on a thread, after each append, every moment stored from this call until `stop`."""
        self._seed()
        thread = threading.Thread(
            target=self._log.run_on_wake,
            args=(stop, self.catch_up, "StarPulse: the policy runner pass failed"),
            name="policy-runner",
            daemon=True,
        )
        thread.start()
        return thread

    def catch_up(self) -> None:
        """Raise every moment stored since the last call."""
        self._seed()
        self._catch_up_tasks()
        self._catch_up_moves()

    def _seed(self) -> None:
        for name, head in ((_TASKS, self._events.last_position), (_MOVES, lambda: self._log.head() or 0)):
            if self._checkpoints.load(name)[0] is None:
                self._checkpoints.save(name, head())

    def _on(self) -> list[PolicyVersion]:
        return [each for each in self._policies.governing() if each.document.get("on")]

    def _catch_up_tasks(self) -> None:
        position = self._checkpoints.load(_TASKS)[0] or 0  # `_seed` saved it
        while batch := self._events.read_after("task", position):
            if policies := self._on():
                for stored in batch:
                    self._task_event(stored, policies)
            position = batch[-1].position
            self._checkpoints.save(_TASKS, position)

    def _catch_up_moves(self) -> None:
        position = self._checkpoints.load(_MOVES)[0] or 0
        tail = self._log.tail(events.MOVES_STREAM, after=position)
        while batch := tail.poll():
            if policies := self._on():
                for entry in batch:
                    self._move(entry, policies)
            self._checkpoints.save(_MOVES, batch[-1].id)

    def _task_event(self, stored: StoredEvent, policies: Sequence[PolicyVersion]) -> None:
        history = self._events.read("task", stored.subject_id)
        before = replay((each for each in history if each.version < stored.version), strict=False)
        after = replay((each for each in history if each.version <= stored.version), strict=False)
        task = {**replay(history, strict=False), "uuid": stored.subject_id}
        if stored.type == "Archived":
            task["archive_reason"] = _archive_reason(history, stored)
        board = self._feed.machines.get(BOARD, {})
        raised = task_hooks(stored.type, stored.payload, before, after, edges_of(board), self._feed.roles, FIELD_NAMES)
        for index, hook in enumerate(raised):
            self._raise(f"{stored.event_id}:{index}", hook, task, policies)

    def _move(self, entry: Entry, policies: Sequence[PolicyVersion]) -> None:
        """A machine's move on the task it names, or on the one task that delivers the pull request it names."""
        move = entry.fields
        if move["machine"] == BOARD:  # a lane move is raised from the task's Events
            return
        task, pull = move.get("task"), None
        if run := _PULL_RUN.fullmatch(move.get("run") or ""):
            pull = (run[1], int(run[2]))
            task = task or self._links.delivering(f"change:github:{pull[0]}:{pull[1]}")
        if not task or not (row := self._row(self._stream(task))):
            return
        hook = transition(move["machine"], move["event"], move["from"], move["to"])
        self._raise(entry.event_id, hook, row, policies, pull)

    def _stream(self, task: str) -> str:
        """The id of the stream holding the History of the task `task` names."""
        with self._log.engine.connect() as db:
            return db.execute(select(task_uuid.of(task))).scalar_one()

    def _row(self, stream: str) -> dict[str, Any]:
        """The task as its History replays, its `uuid` the stream's id; empty for a stream with no History."""
        row = replay(self._events.read("task", stream), strict=False)
        return {**row, "uuid": stream} if row else {}

    def _raise(
        self,
        source: str,
        hook: Mapping[str, Any],
        task: Mapping[str, Any],
        policies: Sequence[PolicyVersion],
        pull: tuple[str, int] | None = None,
    ) -> None:
        left: dict[str, str] = {}  # the state each machine's own post left it in: its read model folds the post later
        for policy in policies:
            name = policy.document["name"]
            for binding in policy.document["bindings"]:
                if not matches(binding["hook"], hook) or self._runs.ran(source, name, binding["name"]):
                    continue
                clauses = binding.get("condition", {}).get("all", [])
                if not holds(clauses, self._facts({each["subject"] for each in clauses}, task, pull)):
                    continue
                action = binding["action"]
                failed = self._act(action, task, f"policy:{source}:{name}:{binding['name']}", pull, left)
                result = "ok" if failed is None else "failed"
                self._runs.record(
                    ActionRun(
                        source, name, policy.version, binding["name"], task["id"], hook, action["kind"], result, failed
                    )
                )

    def _facts(
        self, subjects: set[str], task: Mapping[str, Any], pull: tuple[str, int] | None
    ) -> dict[str, list[Mapping[str, Any]]]:
        """The stored records of each of `subjects`: the task, its session, and the pull request the hook point names or
        else those the task delivers."""
        facts: dict[str, list[Mapping[str, Any]]] = {}
        if "task" in subjects:
            record = {FIELD_NAMES.get(field, field): value for field, value in task.items()}
            lane = {"status": lane_id(record["status"])} if "status" in record else {}  # a policy names a state by key
            facts["task"] = [{**record, **lane}]
        if "session" in subjects:
            held = self._read_model.machine_task("harness", task["uuid"])
            facts["session"] = [] if held is None else [held]
        if "pull_request" in subjects:
            facts["pull_request"] = self._pulls_of(task, pull)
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
        left: dict[str, str],
    ) -> str | None:
        """Run `action` on `task`; why it failed, or None."""
        match action["kind"]:
            case "run_command":
                return self._command(action["command"], task["id"])
            case "set_task_field":
                if action["field"] == "status":
                    return "a status changes only by posting an event"
                return self._edit(task["id"], {action["field"]: action.get("value")})
            case "post_event":
                return self._post(action["machine"], action["event"], task, event_id, left)
            case "post_pull_request_status" | "close_pull_requests" | "merge_pull_requests":
                return self._on_pulls(action, self._pulls_of(task, pull), task.get("archive_reason", ""))
            case "send_message" | "start_session" | "pause_session" | "resume_session" | "stop_session":
                return self._session(action, task)
        return f"no {action['kind']} action yet"

    def _on_pulls(self, action: Mapping[str, Any], pulls: Sequence[Mapping[str, Any]], reason: str) -> str | None:
        """Make the forge call `action` names for each open pull request of `pulls`, a merge for each
        not a draft; why any was refused, or None."""
        if self._forge is None:
            return "no forge is configured"
        failed = []
        for record in pulls:
            ready = action["kind"] != "merge_pull_requests" or not record["isDraft"]  # a draft cannot merge
            if record["state"] != "OPEN" or not ready or (action.get("drafts_only") and not record["isDraft"]):
                continue
            repo, number = record["repo"], record["number"]
            try:
                match action["kind"]:
                    case "post_pull_request_status":
                        self._forge.post_status(
                            repo, record["headRefOid"], action["context"], action["state"], action.get("description")
                        )
                    case "close_pull_requests":
                        self._forge.close_pull_request(repo, number, _commented(action.get("comment"), reason))
                    case "merge_pull_requests":
                        self._forge.merge_pull_request(repo, number)
            except OSError as exc:
                failed.append(f"{repo}#{number}: {exc}")
        return "; ".join(failed)[:_REASON_CAP] or None

    def _session(self, action: Mapping[str, Any], task: Mapping[str, Any]) -> str | None:
        """Ask the session host what `action` names; why it refused, or None. A start messages a live holder and otherwise
        hands the task, its prompt and the dead holder to the task actor, which waits for room, starts and pins."""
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
                case "pause_session":
                    host.pause(name)
                case "resume_session":
                    host.resume(name)
                case "stop_session":
                    host.stop(name)
                case _:
                    verb = action.get("prompt") or "Start"
                    if holder and host.running(holder):
                        host.message(holder, f"{verb} {name}")
                    elif self._starts is None:
                        return "no task actor is configured to start a session"
                    else:
                        self._starts(name, verb, holder)
        except SessionRefused as exc:
            return str(exc)[:_REASON_CAP]
        return None

    def _command(self, command: Sequence[str], task: str) -> str | None:
        argv = [part.replace("{id}", task) for part in command]
        try:
            done = subprocess.run(
                argv, cwd=self._cwd, capture_output=True, text=True, errors="replace", timeout=_COMMAND_S, check=False
            )
        except (OSError, ValueError, subprocess.TimeoutExpired) as exc:  # ValueError: a NUL in an argument
            return str(exc)[:_REASON_CAP]
        if done.returncode == 0:
            return None
        return f"exit {done.returncode}: {(done.stderr.strip() or done.stdout.strip())[-_REASON_CAP:]}"

    def _edit(self, task: str, changes: Mapping[str, Any]) -> str | None:
        if self._editor is None:
            return "the board takes no edit"
        written: Written = self._editor(task, changes, "", actor=POLICY_RUNNER)
        return None if written.ok else written.output

    def _post(
        self, machine: str, event: str, task: Mapping[str, Any], event_id: str, left: dict[str, str]
    ) -> str | None:
        """Post `event` for `task`: the board moves the task along the edge, another machine takes it from its writer.
        A state with no edge for the event is left as it is."""
        drawn = self._machines.get(machine)
        if drawn is None:
            return f"no machine {machine}"
        if machine == BOARD:
            state = lane_id(self._row(task["uuid"])["state"])  # an earlier binding may have moved it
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
            with moved_by(event):
                return self._edit(task["id"], {"status": target})
        posted = events.publish(machine, event, actor=POLICY_RUNNER, task=task["id"], event_id=event_id, log=self._log)
        if posted is None:
            return "the log refused the event"
        left[machine] = target
        return None
