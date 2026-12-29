"""The Temporal adapter: each of a server's workflow types as a workflow, its running executions as active runs and the last day's closed ones as recent runs.

`url` is the Temporal UI server's address (`http://host:8233`), whose HTTP API lists executions of the default namespace.
`Poller.listing` reads every workflow type the server holds, name-sorted, into
the `runs` contract's `Dag` records: a running execution is an `ActiveRun` with the activity it is on, that activity's
attempt and the failure its last attempt ended in; a closed one is a `RecentRun`, and a failed one carries the activity
it failed on, that activity's attempt and the failure. A closed execution never changes, so its history is read once.
Each listing is diffed against what the adapter last emitted, and only the run and workflow events of what changed reach the sink: a workflow's declaration, a run's start, its new
attempt or failure, the activities it enters and leaves, and its end. A step an active run no longer shows is finished (as the run's status once the run is over, else as succeeded): the server does not say how it ended.
A start reaches the page as a `StepStarted` event its starter posts, a close as a completion callback (`POST /intake/temporal-completion`), and each asks `follow` to list the server again; the callback's close and the
listing's are the one run's (`instance`, workflow, run id), so the later one's status and finish time stand. A workflow
is not started from the page: these workflows start from the Board's lifecycle.
"""

import base64
import http.client
import json
import re
import threading
import urllib.parse
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from starpulse.contracts.events.adapter_records import RunEventsSink, RunStatus
from starpulse.contracts.tasks.task_keys import TaskKeys
from starpulse.runs.model import job_rows, run_events
from starpulse.runs.model.rows import UNSETTLED
lazy from starpulse.event_log.log.event_log import EventLog
lazy from starpulse.event_log.wakes.wake import StopEvent
lazy from starpulse.runs.adapters.outbound import keys_of, node
lazy from starpulse.runs.adapters.outbound.resync import follow_resync
lazy from starpulse.runs.application.queries.stored_jobs import unsettled

#: How many closed runs, failed and of any status, each listing asks for; the server answers newest first.
RECENT_LIMIT = 100
#: How many running executions a listing asks for.
ACTIVE_LIMIT = 200
#: How far before its newest closed run a listing looks for runs closed since, which a visibility store can show late.
_CLOSED_OVERLAP = timedelta(minutes=2)
_HISTORY_EVENTS = 20
#: The most run ids one query by id names.
_BY_ID = 50
#: The most events one graph reads and the most nodes it draws; a longer history is listed, not drawn.
_GRAPH_EVENTS = 500
_GRAPH_NODES = 60
_TIMEOUT = 10.0
_NAMESPACE = "/api/v1/namespaces/default"
_UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
_STATUS: dict[str, RunStatus] = {
    "RUNNING": RunStatus.RUNNING,
    "COMPLETED": RunStatus.SUCCEEDED,
    "CONTINUED_AS_NEW": RunStatus.SUCCEEDED,
    "FAILED": RunStatus.FAILED,
    "TIMED_OUT": RunStatus.FAILED,
    "TERMINATED": RunStatus.ABORTED,
    "CANCELED": RunStatus.ABORTED,
}
_FAILURE_WIDTH = 240


_connections = threading.local()


def get(url: str) -> dict:
    """The JSON the server at `url` answers, over the thread's open connection to it; a failure to reach it raises `OSError`."""
    parts = urllib.parse.urlsplit(url)
    target = f"{parts.path}?{parts.query}" if parts.query else parts.path
    kept = getattr(_connections, parts.netloc, None)
    for conn in (kept, None) if kept else (None,):
        conn = conn or (http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection)(
            parts.netloc, timeout=_TIMEOUT
        )
        try:
            conn.request("GET", target)
            response = conn.getresponse()
            body = response.read()
        except (OSError, http.client.HTTPException) as error:
            conn.close()
            setattr(_connections, parts.netloc, None)
            failure = error
            continue
        setattr(_connections, parts.netloc, conn)
        if response.status >= 400:
            raise OSError(f"{response.status} {response.reason}: {url}")
        return json.loads(body)
    raise OSError(str(failure)) from failure


def task_of(workflow_id: str, keys: TaskKeys) -> str | None:
    """The Board task a workflow id names, else None: the board's key for `task-lifecycle/<key>/org/repo` or a bare
    key, the lowercase UUID for `task-lifecycle/<uuid>/org/repo`."""
    found = re.search(f"{keys.key.pattern}|{_UUID}", workflow_id, re.IGNORECASE)
    return None if not found else keys.canonical(found[0]) if keys.matches(found[0]) else found[0].lower()


def _iso(timestamp: str | None) -> str:
    """A server timestamp as ISO 8601 UTC to the second, or empty when it has none."""
    if not timestamp:
        return ""
    return datetime.fromisoformat(timestamp).astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _message(failure: dict | None) -> str | None:
    """The first line of the deepest message of a failure and its causes, which is the one that names what went wrong."""
    message = None
    while failure:
        message = failure.get("message") or message
        failure = failure.get("cause")
    lines = (message or "").strip().splitlines()
    return lines[0][:_FAILURE_WIDTH] if lines else None


def _close(execution: dict) -> datetime:
    return datetime.fromisoformat(execution["closeTime"])


def _short(status: str) -> str:
    return status.removeprefix("WORKFLOW_EXECUTION_STATUS_")


def _status(execution: dict) -> RunStatus:
    return _STATUS.get(_short(execution["status"]), RunStatus.FAILED)


#: The history events that open a node.
_OPENING = ("ACTIVITY_TASK_SCHEDULED", "START_CHILD_WORKFLOW_EXECUTION_INITIATED")
_STATE: dict[str, RunStatus] = {
    "ACTIVITY_TASK_STARTED": RunStatus.RUNNING,
    "CHILD_WORKFLOW_EXECUTION_STARTED": RunStatus.RUNNING,
    "ACTIVITY_TASK_COMPLETED": RunStatus.SUCCEEDED,
    "CHILD_WORKFLOW_EXECUTION_COMPLETED": RunStatus.SUCCEEDED,
    "ACTIVITY_TASK_FAILED": RunStatus.FAILED,
    "ACTIVITY_TASK_TIMED_OUT": RunStatus.FAILED,
    "CHILD_WORKFLOW_EXECUTION_FAILED": RunStatus.FAILED,
    "CHILD_WORKFLOW_EXECUTION_TIMED_OUT": RunStatus.FAILED,
    "START_CHILD_WORKFLOW_EXECUTION_FAILED": RunStatus.FAILED,
    "ACTIVITY_TASK_CANCELED": RunStatus.ABORTED,
    "CHILD_WORKFLOW_EXECUTION_CANCELED": RunStatus.ABORTED,
    "CHILD_WORKFLOW_EXECUTION_TERMINATED": RunStatus.ABORTED,
}
_COMMAND_STEP = "run_command_step"


def _label(attributes: dict) -> str:
    """The name of an activity or child workflow; a command step is named by the `id` of the step its second input holds."""
    name = attributes.get("activityType", {}).get("name") or attributes["workflowType"]["name"]
    try:
        step = (
            json.loads(base64.b64decode(attributes["input"]["payloads"][1]["data"])).get("id")
            if name == _COMMAND_STEP
            else None
        )
    except KeyError, IndexError, ValueError, AttributeError:
        step = None
    return step if isinstance(step, str) and step else name


def _nodes(events: list[dict], started: set[str]) -> list[dict]:
    """The activities and child workflows of a workflow's history as nodes, each waiting on the nodes that had closed when it opened.

    An edge is scheduling order, not a declared dependency; one the other edges already imply is dropped. A queued activity
    whose id is in `started` is running: the server writes no start event to the history of an activity it retries. Any field missing,
    an event about an unopened node, or more than `_GRAPH_NODES` nodes raises, so the run is listed rather than drawn.
    """
    opened: dict[int, dict] = {}
    for e in events:
        kind, number = e["eventType"].removeprefix("EVENT_TYPE_"), int(e["eventId"])
        attributes = next((v for k, v in e.items() if k.endswith("EventAttributes")), {})
        if kind in _OPENING:
            label = _label(attributes)
            same = sum(n["label"].partition(" #")[0] == label for n in opened.values())
            opened[number] = {
                "id": number,
                "label": label if not same else f"{label} #{same + 1}",
                "status": RunStatus.RUNNING if attributes.get("activityId") in started else RunStatus.QUEUED,
                "closed": 0,
                "attempt": 1,
            }
        elif kind in _STATE:
            found = opened[int(attributes.get("scheduledEventId") or attributes["initiatedEventId"])]
            found["status"] = _STATE[kind]
            found["attempt"] = attributes.get("attempt") or found["attempt"]
            found["closed"] = number if _STATE[kind] != RunStatus.RUNNING else 0
    if len(opened) > _GRAPH_NODES:
        raise ValueError("too many nodes to draw")
    nodes = list(opened.values())
    out = []
    for n in nodes:
        before = [m for m in nodes if m["closed"] and m["closed"] < n["id"]]
        waits = [m["label"] for m in before if not any(m["closed"] < x["id"] for x in before)]
        out.append(node(n["label"], waits, n["status"], f"attempt {n['attempt']}" if n["attempt"] > 1 else None))
    return out


class Poller:
    """Reads the server into `Dag` records, remembering what a closed run's history said, and emits what each reading changed."""

    def __init__(
        self,
        sink: RunEventsSink,
        fetch: Callable[[str], dict],
        url: str,
        keys: TaskKeys,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        held: Callable[[], set[str]] = set,
    ) -> None:
        self.sink, self.fetch, self.base, self.keys, self.clock = sink, fetch, url.rstrip("/"), keys, clock
        self.held = held  # the ids of the runs the Run History holds as not over, whatever this poller emitted
        self.emitted: dict[
            tuple[str, str, str, str], dict
        ] = {}  # (event, workflow, run id, step) -> the entry the sink last took
        self.running: set[tuple[str, str, str]] = set()  # (workflow, run id, step) the sink last took as not over
        self.declared: dict[
            str, float
        ] = {}  # workflow -> when it was first seen, so a declaration refused and tried again is the same event
        self.closed: dict[str, dict] = {}  # run id -> the failure details of a closed run, which never change
        self.drawn: dict[str, list[dict]] = {}  # run id -> the nodes of a closed run, which never change
        self.started: dict[str, set[str]] = {}  # run id -> the ids of the activities a running run has executing now
        self.ended: dict[
            str, dict
        ] = {}  # run id -> its closed execution, from the last listing of the day's closed runs

    def _list(self, query: str, limit: int) -> list[dict]:
        params = urllib.parse.urlencode({"query": query, "pageSize": limit})
        return self.fetch(f"{self.base}{_NAMESPACE}/workflows?{params}").get("executions") or []

    def _history(self, execution: dict) -> dict:
        """The activity a closed run ended on, its attempt and the failure; empty for a run that did not fail."""
        workflow_id, run_id = execution["execution"]["workflowId"], execution["execution"]["runId"]
        if run_id in self.closed:
            return self.closed[run_id]
        details: dict = {}
        if _status(execution) == RunStatus.FAILED:
            params = urllib.parse.urlencode({"execution.runId": run_id, "maximumPageSize": _HISTORY_EVENTS})
            quoted = urllib.parse.quote(workflow_id, safe="")
            events = self.fetch(f"{self.base}{_NAMESPACE}/workflows/{quoted}/history-reverse?{params}")["history"][
                "events"
            ]
            details = _failure_of(events)
        self.closed[run_id] = details
        return details

    def _graph(self, execution: dict, live: bool) -> list[dict]:
        """The nodes of the workflow `execution`, or none when the server cannot give or the adapter cannot read its history: the page then lists the run."""
        workflow_id, run_id = execution["execution"]["workflowId"], execution["execution"]["runId"]
        if run_id in self.drawn:
            return self.drawn[run_id]
        params = urllib.parse.urlencode({"execution.runId": run_id, "maximumPageSize": _GRAPH_EVENTS})
        try:
            history = self.fetch(
                f"{self.base}{_NAMESPACE}/workflows/{urllib.parse.quote(workflow_id, safe='')}/history?{params}"
            )
            if history.get("nextPageToken"):
                raise ValueError("history is longer than one page")
            nodes = _nodes(history["history"]["events"], self.started.get(run_id, set()))
        except OSError:
            return []
        except ValueError, KeyError, TypeError, AttributeError:
            nodes = []
        if not live:
            self.drawn[run_id] = nodes
        return nodes

    def _active(self, execution: dict) -> dict:
        workflow_id, run_id = execution["execution"]["workflowId"], execution["execution"]["runId"]
        quoted = urllib.parse.quote(workflow_id, safe="")
        described = self.fetch(f"{self.base}{_NAMESPACE}/workflows/{quoted}?execution.runId={run_id}")
        entered = sorted(described.get("pendingActivities") or [], key=lambda a: a.get("lastStartedTime") or "")
        current = entered[-1] if entered else {}
        self.started[run_id] = {a["activityId"] for a in entered if a.get("state") == "PENDING_ACTIVITY_STATE_STARTED"}
        return {
            "runId": run_id,
            "url": f"{self.base}/namespaces/default/workflows/{quoted}/{run_id}",
            "status": RunStatus.RUNNING,
            "raw": None,
            "startedAt": _iso(execution["startTime"]),
            "step": current.get("activityType", {}).get("name", ""),
            "stepStartedAt": _iso(current.get("lastStartedTime")),
            "steps": {a["activityType"]["name"]: RunStatus.RUNNING for a in entered},
            "task": task_of(workflow_id, self.keys),
            "attempt": current.get("attempt"),
            "failure": _message(current.get("lastFailure")),
        }

    def _recent(self, execution: dict) -> dict:
        workflow_id, run_id = execution["execution"]["workflowId"], execution["execution"]["runId"]
        details = self._history(execution)
        quoted = urllib.parse.quote(workflow_id, safe="")
        return {
            "runId": run_id,
            "task": task_of(workflow_id, self.keys),
            "url": f"{self.base}/namespaces/default/workflows/{quoted}/{run_id}",
            "status": _status(execution),
            "raw": _short(execution["status"]),
            "startedAt": _iso(execution["startTime"]),
            "finishedAt": _iso(execution.get("closeTime")),
            "params": {},
            "steps": {details["activity"]: RunStatus.FAILED} if details.get("activity") else {},
            "attempt": details.get("attempt"),
            "failure": details.get("failure"),
        }

    def _closed(self, since: datetime) -> list[dict]:
        """The closed executions of the day after `since`, newest first of each kind (failed or any): the ones kept from the
        last listing and the ones closed after them; a first listing, or a page of those full, reads the day again."""
        stamp = "%Y-%m-%dT%H:%M:%SZ"
        kept = {run: e for run, e in self.ended.items() if _close(e) > since}
        if kept:
            after = max(map(_close, kept.values())) - _CLOSED_OVERLAP
            fresh = self._list(f'ExecutionStatus!="Running" AND CloseTime > "{after.strftime(stamp)}"', RECENT_LIMIT)
            if len(fresh) < RECENT_LIMIT:
                kept |= {e["execution"]["runId"]: e for e in fresh}
                newest = sorted(kept.values(), key=_close, reverse=True)
                failed = [e for e in newest if _status(e) == RunStatus.FAILED]
                return [*newest[:RECENT_LIMIT], *failed[:RECENT_LIMIT]]
        window = f'CloseTime > "{since.strftime(stamp)}"'
        failed = self._list(f'ExecutionStatus IN ("Failed","TimedOut") AND {window}', RECENT_LIMIT)
        closed = self._list(f'ExecutionStatus!="Running" AND {window}', RECENT_LIMIT)
        return [*closed, *failed]

    def _settled(self, listed: set[str]) -> dict[str, dict]:
        """The runs the Run History holds as not over, or whose steps this poller emitted as running and has not seen the
        sink take the finish of, that the listing omits and the server has closed, by run id."""
        unfinished = self.held() | {run for _, run, _ in self.running}
        asked = sorted(run for run in unfinished - listed if re.fullmatch(_UUID, run))
        found = [
            e
            for at in range(0, len(asked), _BY_ID)
            for e in self._list(" OR ".join(f'RunId="{run}"' for run in asked[at : at + _BY_ID]), _BY_ID)
        ]
        return {e["execution"]["runId"]: e for e in found if _status(e) != RunStatus.RUNNING}

    def listing(self, now: datetime) -> list[dict]:
        """One workflow per type the server runs or ran in the day, with its running executions and its closed ones of the day before `now`."""
        running = self._list('ExecutionStatus="Running"', ACTIVE_LIMIT)
        newest = {e["execution"]["runId"]: e for e in self._closed(now - timedelta(days=1))}
        self.ended = newest
        closed = newest | self._settled({e["execution"]["runId"] for e in running} | newest.keys())
        names = sorted({e["type"]["name"] for e in [*running, *closed.values()]})
        dags = [
            self._workflow(name, [e for e in running if e["type"]["name"] == name], closed.values()) for name in names
        ]
        self.closed = {run: seen for run, seen in self.closed.items() if run in closed}
        self.drawn = {run: seen for run, seen in self.drawn.items() if run in closed}
        return dags

    def _workflow(self, name: str, running: list[dict], closed) -> dict:
        active = sorted((self._active(e) for e in running), key=lambda run: run["startedAt"])
        recent = sorted(
            (self._recent(e) for e in closed if e["type"]["name"] == name),
            key=lambda run: run["finishedAt"],
            reverse=True,
        )
        latest = max(active, key=lambda run: run["startedAt"]) if active else recent[0] if recent else None
        by_run = {e["execution"]["runId"]: e for e in [*running, *closed]}
        return {
            "name": name,
            "status": RunStatus.RUNNING if active else latest["status"] if latest else RunStatus.NOT_STARTED,
            "raw": None,
            "runId": latest["runId"] if latest else "",
            "startedAt": latest["startedAt"] if latest else "",
            "finishedAt": "" if active or not latest else latest["finishedAt"],
            "steps": self._graph(by_run[latest["runId"]], live=bool(active)) if latest else [],
            "schedule": [],
            "rerun": None,
            "active": active,
            "recent": recent,
        }

    def _entries(self, dag: dict, now: float) -> list[dict]:
        """The events of the workflow `dag` that differ from those the sink last took, and the finish of each step the
        runs it lists no longer have running."""
        name = dag["name"]
        declaration, *runs = job_rows.report_entries("", [dag], "", self.declared.setdefault(name, now))
        # a change that carries no start URL keeps the one an earlier import gave the workflow
        entries = [{k: v for k, v in declaration.items() if k != "start_url"} | {"event": "WorkflowChanged"}, *runs]
        stepping = {(name, e["run_id"], e["step"]) for e in entries if e.get("step")}
        ended = {e["run_id"]: e["status"] for e in entries if e["event"] == "StepFinished" and "step" not in e}
        listed = {e["run_id"] for e in entries if "run_id" in e}
        left = [
            (flow, run, step) for flow, run, step in sorted(self.running - stepping) if flow == name and run in listed
        ]
        finished = [
            run_events.entry("StepFinished", flow, run, ended.get(run, RunStatus.SUCCEEDED), now=now, step=step)
            for flow, run, step in left
        ]
        return [e for e in [*entries, *finished] if self.emitted.get(_key(e)) != e]

    def _emit(self, dags: list[dict], now: float) -> None:
        """Emit what `dags` changed since the last emit; the first entry the sink refuses raises `OSError` and leaves it, and
        every entry after it, to the next reading."""
        for dag in dags:
            for entry in self._entries(dag, now):
                if not self.sink.emit(entry):
                    raise OSError("the Run History did not take the event")
                self.emitted[_key(entry)] = entry
                if step := entry.get("step"):
                    spot = (entry["workflow"], entry["run_id"], step)
                    (self.running.add if entry["status"] in UNSETTLED else self.running.discard)(spot)
        live = {(dag["name"], run["runId"]) for dag in dags for run in [*dag["active"], *dag["recent"]]}
        self.emitted = {k: v for k, v in self.emitted.items() if not k[2] or k[1:3] in live}
        self.running = {spot for spot in self.running if spot[:2] in live}

    def read(self) -> None:
        """List the server and emit what changed; when it cannot be read, or the Run History does not take an event, the last
        emitted reading stays, the error shows, and the next reading emits the change again."""
        try:
            now = self.clock()
            self._emit(self.listing(now), now.timestamp())
            self.sink.set_error(None)
        except OSError as exc:
            self.sink.set_error(str(exc))
        except (ValueError, KeyError, TypeError) as exc:  # an answer not in the shape `listing` reads
            self.sink.set_error(f"unreadable response ({type(exc).__name__}: {exc})")


def _key(entry: dict) -> tuple[str, str, str, str]:
    return entry["event"], entry["workflow"], entry.get("run_id", ""), entry.get("step", "")


def _failure_of(events: list[dict]) -> dict:
    """The activity, attempt and failure a failed run's history (newest event first) ended on."""
    details: dict = {}
    for event in events:
        failure = event.get("workflowExecutionFailedEventAttributes", {}).get("failure")
        if failure:
            info = failure.get("activityFailureInfo") or {}
            details = {"failure": _message(failure), "activity": info.get("activityType", {}).get("name")}
            started = next((e for e in events if e["eventId"] == info.get("startedEventId")), {})
            attributes = started.get("activityTaskStartedEventAttributes", {})
            return details | {"attempt": attributes.get("attempt")}
    return details


def follow(url: str, runs: RunEventsSink, log: EventLog, stop: StopEvent | None = None) -> None:
    """Show the workflows of the server at `url` on `runs`: listed once now, then again for each resync signal
    naming the instance (`follow_resync`), which every run event pushed under the instance's name sends
    (`CloudEventsIngest.write`): a start its starter posts, a close the server's completion callback."""
    instance = getattr(runs, "instance", None) or ""
    poller = Poller(runs, get, url, keys_of(runs), held=lambda: {run for _, run in unsettled(log.engine, instance)})
    one_read = threading.Lock()

    def relist() -> None:
        with one_read:
            poller.read()

    follow_resync(log, instance, relist, stop or StopEvent())
    threading.Thread(target=relist, name="temporal-runs", daemon=True).start()
