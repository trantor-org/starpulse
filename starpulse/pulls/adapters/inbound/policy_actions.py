"""What the task actor does for a moment a policy binds to: the bindings of the policies that are on that it matches, and
the actions they name, each counted on `/metrics` as `starpulse_policy_actions_total`.

A moment arrives as an entry the engine raised (`event_log.moments`): a task Event or a machine's move. The task's facts
are read from its row as it stands when the action runs, so no History is read. The moment is acked after its actions, so
one cut short by a crash runs again, and an action it took before the crash with it. Every write is made as the task
actor.
"""

import logging
import re
import subprocess
import threading
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from sqlalchemy import select

from starpulse.board.adapters.alert_owner_metrics import escape_label
from starpulse.board.adapters.task_history import ARCHIVED_PREFIX, FIELD_NAMES
from starpulse.board.adapters.task_links import TaskLinks
from starpulse.board.model.board_feed import BoardFeed
from starpulse.board.model.seam import TASK_ACTOR, TaskEditor, Written, chain_depth, chained, moved_by
from starpulse.event_log import events, moments
from starpulse.event_log.event_log import Entry, EventLog
from starpulse.event_log.readmodel import rows, task_uuid
from starpulse.event_log.readmodel.fold import replay
from starpulse.event_log.readmodel.read_model import ReadModel
from starpulse.event_log.store import EventStore
from starpulse.event_log.store.policy_registry import PolicyRegistry, PolicyVersion
from starpulse.github.ports.forge import Forge
from starpulse.pulls.adapters.outbound.pulls import PullStore
from starpulse.pulls.model.hooks import BOARD, edges_of, holds, matches, task_hooks, transition
from starpulse.sessions.ports.session import SessionHost, SessionRefused

__all__ = ["ACTIONS_METRIC", "MAX_CHAIN", "SKIPPED_METRIC", "Moment", "PolicyActions"]

logger = logging.getLogger(__name__)

ACTIONS_METRIC = "starpulse_policy_actions_total"
SKIPPED_METRIC = "starpulse_policy_actions_skipped_total"
#: How many policy actions may follow one another from a moment no policy action caused; a moment this deep acts on nothing.
MAX_CHAIN = 3

#: A moment's task as its row stands, the hook points it raises and the pull request it names.
Moment = tuple[dict[str, Any], list[dict[str, Any]], tuple[str, int] | None]

#: How long a binding's command may run.
_COMMAND_S = 60.0
#: How much of a failed command's output a logged reason keeps.
_REASON_CAP = 2000


def _archive_reason(comments: Sequence[Mapping[str, Any]]) -> str:
    """The reason an archive records: the comment written just before it, empty when it gave none."""
    text = str(comments[-1].get("text", "")) if comments else ""
    return text.removeprefix(ARCHIVED_PREFIX).strip() if text.startswith(ARCHIVED_PREFIX) else ""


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
        edit: TaskEditor | None,
        *,
        machines: Mapping[str, Mapping[str, Any]],
        pulls: PullStore | None = None,
        cwd: Path | None = None,
        forge: Forge | None = None,
        sessions: SessionHost | None = None,
    ) -> None:
        self._log = log
        self._feed = feed
        self._editor = edit
        self._machines = machines
        self._read_model = ReadModel(log.engine)
        self._pulls = pulls if pulls is not None else PullStore(log.engine)
        self._cwd = cwd
        self._forge = forge
        self._sessions = sessions
        self._links = TaskLinks(log.engine)
        self._policies = PolicyRegistry(log.engine)
        self._counted: Counter[tuple[str, str, str, str]] = Counter()  # (policy, binding, action, outcome) -> actions
        self._skipped: Counter[tuple[str, str]] = Counter()  # (policy, binding) -> runs the chain limit refused
        self._counting = threading.Lock()
        self._events = EventStore(log.engine)

    def run(self, entry: Entry, moment: Moment, starts: Callable[[str, str, str], None]) -> None:
        """Carry out the actions of the bindings the moment `entry`, resolved to `moment`, matches; `starts` is how a
        start is handed on."""
        if not (policies := [each for each in self._policies.governing() if each.document.get("on")]):
            return
        task, raised, pull = moment
        depth = int(entry.fields.get("depth") or 0)  # the policy actions that led to this moment
        for index, hook in enumerate(raised):
            source = f"{entry.event_id}:{index}" if entry.stream == moments.STREAM else entry.event_id
            self._raise(source, hook, task, policies, pull, starts, depth)

    def resolve(self, entry: Entry) -> Moment | None:
        """The task a moment names as its row stands, the hook points it raises and the pull request it names."""
        fields = entry.fields
        if entry.stream == moments.STREAM:
            archived = fields["type"] == "Archived"
            if not (row := self._row(fields["task"], fields["version"], comments=archived)):
                return None
            if archived:
                row["archive_reason"] = _archive_reason(row["comments"])
            board = self._feed.machines.get(BOARD, {})
            hooks = task_hooks(
                fields["type"], fields["payload"], row, row, edges_of(board), self._feed.roles, FIELD_NAMES
            )
            return row, hooks, None
        if fields["machine"] == BOARD:  # a lane move is raised from the task's Event
            return None
        pull = _pull_of_run(fields)
        name = fields.get("task") or (self._links.delivering(f"change:github:{pull[0]}:{pull[1]}") if pull else None)
        if not name or not (row := self._row(self._stream(name))):
            return None
        return row, [transition(fields["machine"], fields["event"], fields["from"], fields["to"])], pull

    def _stream(self, task: str) -> str:
        """The id of the stream holding the History of the task `task` names."""
        with self._log.engine.connect() as db:
            return db.execute(select(task_uuid.of(task))).scalar_one()

    def _row(self, stream: str, version: int = 0, *, comments: bool = False) -> dict[str, Any]:
        """The task as its row stands, its `uuid` the stream's id; empty for a stream with no row. A row the read model
        has not yet folded up to `version`, the Event that raised the moment, is read from that task's History instead,
        the one read of it a lagging fold costs."""
        with self._log.engine.connect() as db:
            row, _ = rows.load_at(db, stream, with_comments=comments)
        if row is None or row["version"] < version:
            held = [each for each in self._events.read("task", stream) if each.version <= version or not version]
            row = replay(held, strict=False) if held else None
        return {**row, "uuid": stream} if row else {}

    def _raise(
        self,
        source: str,
        hook: Mapping[str, Any],
        task: Mapping[str, Any],
        policies: Sequence[PolicyVersion],
        pull: tuple[str, int] | None,
        starts: Callable[[str, str, str], None],
        depth: int,
    ) -> None:
        left: dict[str, str] = {}  # the state each machine's own post left it in: its read model folds the post later
        for policy in policies:
            name = policy.document["name"]
            for binding in policy.document["bindings"]:
                if not matches(binding["hook"], hook):
                    continue
                clauses = binding.get("condition", {}).get("all", [])
                if not holds(clauses, self._facts({each["subject"] for each in clauses}, task, pull)):
                    continue
                if depth >= MAX_CHAIN:
                    with self._counting:
                        self._skipped[name, binding["name"]] += 1
                    continue
                action = binding["action"]
                with chained(depth + 1):  # what the action writes is a moment one action deeper
                    failed = self._act(action, task, f"policy:{source}:{name}:{binding['name']}", pull, left, starts)
                if failed is not None:
                    logger.warning("policy %s binding %s: %s failed: %s", name, binding["name"], action["kind"], failed)
                with self._counting:
                    self._counted[name, binding["name"], action["kind"], "ok" if failed is None else "failed"] += 1

    def metric_lines(self) -> list[str]:
        """The exposition of the actions taken since this process started, one series for each policy, binding, action
        and outcome."""
        with self._counting:
            counted = sorted(self._counted.items())
            skipped = sorted(self._skipped.items())
        return [
            f"# HELP {ACTIONS_METRIC} Actions the task actor took for a policy binding, by outcome.",
            f"# TYPE {ACTIONS_METRIC} counter",
            *(
                f'{ACTIONS_METRIC}{{policy="{escape_label(policy)}",binding="{escape_label(binding)}",'
                f'action="{action}",outcome="{outcome}"}} {count}'
                for (policy, binding, action, outcome), count in counted
            ),
            f"# HELP {SKIPPED_METRIC} Runs of a policy binding the chain limit refused, by policy and binding.",
            f"# TYPE {SKIPPED_METRIC} counter",
            *(
                f'{SKIPPED_METRIC}{{policy="{escape_label(policy)}",binding="{escape_label(binding)}"}} {count}'
                for (policy, binding), count in skipped
            ),
        ]

    def _facts(
        self, subjects: set[str], task: Mapping[str, Any], pull: tuple[str, int] | None
    ) -> dict[str, list[Mapping[str, Any]]]:
        """The stored records of each of `subjects`: the task, its session, and the pull request the hook point names or
        else those the task delivers."""
        facts: dict[str, list[Mapping[str, Any]]] = {}
        if "task" in subjects:
            record = {FIELD_NAMES.get(field, field): value for field, value in task.items()}
            lane = (
                {"status": self._feed.roles.keyed(record["status"])} if "status" in record else {}
            )  # a policy names a state by key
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
        starts: Callable[[str, str, str], None],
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
                return self._session(action, task, starts)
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

    def _session(
        self, action: Mapping[str, Any], task: Mapping[str, Any], starts: Callable[[str, str, str], None]
    ) -> str | None:
        """Ask the session host what `action` names; why it refused, or None. A start messages a live holder and otherwise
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
                    else:
                        starts(name, verb, holder)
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
        written: Written = self._editor(task, changes, "", actor=TASK_ACTOR)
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
            with moved_by(event):
                return self._edit(task["id"], {"status": target})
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
