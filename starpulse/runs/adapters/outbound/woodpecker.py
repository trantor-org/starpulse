"""The Woodpecker adapter: each pipeline event of a repository as a workflow, its running pipelines as active runs and its closed ones as recent runs, emitted as the run and workflow events each reading adds (`Emitted`).

It holds the server's event stream (`Stream`), the one reader of it: each pipeline state change is logged on
`runs:pipelines` for other consumers, and the listing is read again for a change of its own repository.

`url` is the server's address and the repository (`http://host:8004/owner/name`); the token comes from `WOODPECKER_TOKEN`.
"""

import base64
import json
import logging
import os
import re
import threading
import time
import urllib.parse
from collections import OrderedDict
from collections.abc import Callable, Iterable, Mapping
from datetime import UTC, datetime
from typing import Any

lazy import httpx2
lazy import yaml

from starpulse.contracts.events.adapter_records import RunEventsSink, RunStatus
from starpulse.contracts.tasks.task_keys import TaskKeys
from starpulse.runs.model.run_events import PIPELINES
lazy from starpulse.event_log.log.event_log import EventLog
lazy from starpulse.event_log.wakes.wake import StopEvent
lazy from starpulse.runs.adapters.outbound import Emitted, keys_of, node
lazy from starpulse.runs.adapters.outbound.resync import follow_resync
lazy from starpulse.runs.application.queries.stored_jobs import unsettled
lazy from starpulse.yaml_load import load_yaml

logger = logging.getLogger(__name__)

#: The pipeline events shown first, in the order the page lists them; any other event the server reports follows.
EVENTS = ("pull_request", "push", "cron", "manual")

#: The worker that runs this adapter (`starpulse.runs.model.opt_in`): `serve` supervises it as a child.
WORKER = "woodpecker"

#: How many of the repository's newest pipelines each listing asks for.
PIPELINE_LIMIT = 60
_TIMEOUT = 10.0
#: The server pings the event stream every 30 s, so a read this long without a byte is a dead stream.
STREAM_TIMEOUT = 120
RECONNECT_S = 5.0
#: How far back a connect reads ended pipelines, in seconds, so a change while the stream was down is not lost.
CATCH_UP_SECONDS = 600
#: The pipelines whose last state is remembered; an older one only logs its state again.
REMEMBERED = 1024
_LIVE = ("created", "pending", "running", "blocked")
_PULL = re.compile(r"^refs/pull/(\d+)/")
_STATUS: dict[str, RunStatus] = {
    "running": RunStatus.RUNNING,
    "created": RunStatus.QUEUED,
    "pending": RunStatus.QUEUED,
    "blocked": RunStatus.QUEUED,
    "success": RunStatus.SUCCEEDED,
    "failure": RunStatus.FAILED,
    "error": RunStatus.FAILED,
    "killed": RunStatus.ABORTED,
    "canceled": RunStatus.ABORTED,
    "declined": RunStatus.ABORTED,
    "skipped": RunStatus.SKIPPED,
}
_OPEN = (RunStatus.RUNNING, RunStatus.QUEUED)


def headers() -> dict[str, str]:
    """The headers of a GET carrying the server's token from `WOODPECKER_TOKEN`."""
    return {"Authorization": f"Bearer {os.environ.get('WOODPECKER_TOKEN', '')}"}


def get(url: str):
    """The JSON the server at `url` answers; a failure to reach it, or a refusal, raises `OSError`, a 404 as
    `FileNotFoundError`."""
    try:
        return (
            httpx2.request("GET", url, headers=headers(), timeout=_TIMEOUT, follow_redirects=True)
            .raise_for_status()
            .json()
        )
    except httpx2.HTTPError as exc:
        gone = isinstance(exc, httpx2.HTTPStatusError) and exc.response.status_code == 404
        raise (FileNotFoundError if gone else OSError)(str(exc)) from exc


def _iso(epoch: int | None) -> str:
    """A server epoch second as ISO 8601 UTC to the second, or empty when it has none."""
    return datetime.fromtimestamp(epoch, UTC).strftime("%Y-%m-%dT%H:%M:%SZ") if epoch else ""


def _status(name: str) -> RunStatus:
    return _STATUS.get(name, RunStatus.FAILED)


def _task(pipe: dict, keys: TaskKeys) -> str | None:
    found = keys.key.search(f"{pipe.get('refspec', '')} {pipe.get('title', '')}")
    return keys.canonical(found[0]) if found else None


def _pull(pipe: dict) -> int | None:
    found = _PULL.match(pipe.get("ref", ""))
    return int(found[1]) if found else None


def _split(url: str) -> tuple[str, str]:
    """The server's base address and the `owner/name` of the repository in `url`."""
    parts = urllib.parse.urlsplit(url)
    repo = parts.path.strip("/")
    if repo.count("/") != 1:
        raise ValueError(f"woodpecker url {url!r} must end in the repository, owner/name")
    return f"{parts.scheme}://{parts.netloc}", repo


def _nodes(workflows: list[dict], needs: dict[str, list[str]]) -> list[dict]:
    """The graph of a pipeline: a node per workflow, waiting on the workflows its file names, and per non-service step.

    A step waits on its `depends_on`; one with none waits on the clone step (or the workflow) when a sibling declares
    `depends_on`, and otherwise the steps chain in the order they run. Any field missing raises `KeyError`.
    """
    names = {w["name"] for w in workflows}
    out = []
    for w in workflows:
        wf = w["name"]
        out.append(node(wf, [d for d in needs.get(wf, []) if d in names], _status(w["state"])))
        steps = sorted(
            (c for c in w.get("children") or [] if c.get("type") != "service"), key=lambda c: c.get("pid", 0)
        )
        waits = any(c.get("depends_on") for c in steps)
        known = {c["name"] for c in steps}
        clone = next((f"{wf} / {c['name']}" for c in steps if c.get("type") == "clone"), wf)
        before = wf
        for c in steps:
            label = f"{wf} / {c['name']}"
            declared = [f"{wf} / {d}" for d in c.get("depends_on") or [] if d in known and d != c["name"]]
            ahead = [before] if not waits or c.get("type") == "clone" else declared or [clone]
            out.append(node(label, ahead, _status(c["state"])))
            before = label
    return out


class Poller:
    """Reads the server into `Dag` records and emits what each adds, remembering what a closed pipeline's detail said."""

    def __init__(
        self,
        sink: RunEventsSink,
        fetch: Callable[[str], object],
        url: str,
        keys: TaskKeys,
        clock: Callable[[], float] = time.time,
        unsettled: Callable[[], Mapping[tuple[str, str], float | None]] = dict,
    ) -> None:
        self.sink, self.fetch, self.keys, self.unsettled = sink, fetch, keys, unsettled
        self.emitted = Emitted(sink, clock)
        self.server, self.repo = _split(url)
        self.repo_id: int | None = None
        self._reading = threading.Lock()
        self.seen: dict[
            tuple[int, str], dict
        ] = {}  # (pipeline number, status) -> its detail; a closed one never changes
        self.needs: dict[
            int, dict[str, list[str]]
        ] = {}  # pipeline number -> the workflows each workflow's file waits on

    def _api(self, path: str):
        return self.fetch(f"{self.server}/api/repos/{path}")

    def _id(self) -> int:
        if self.repo_id is None:
            self.repo_id = self._api(f"lookup/{self.repo}")["id"]
        return self.repo_id

    def _detail(self, pipe: dict) -> dict:
        key = (pipe["number"], pipe["status"])
        if key not in self.seen:
            self.seen[key] = self._api(f"{self._id()}/pipelines/{pipe['number']}")
        return self.seen[key]

    def _steps(self, pipe: dict) -> dict[str, dict]:
        """Each step of `pipe` as the server reports it, by `workflow / step`; a service container is no step."""
        return {
            f"{w['name']} / {c['name']}": c
            for w in self._detail(pipe).get("workflows") or []
            for c in w.get("children") or []
            if c.get("type") != "service"
        }

    def _needs(self, number: int) -> dict[str, list[str]]:
        if number not in self.needs:
            files = self._api(f"{self._id()}/pipelines/{number}/config")
            loaded = {
                f["name"]: load_yaml(base64.b64decode(f["data"], validate=True)).get("depends_on") or [] for f in files
            }
            self.needs[number] = {n: [d] if isinstance(d, str) else d for n, d in loaded.items()}
        return self.needs[number]

    def _graph(self, pipe: dict | None) -> list[dict]:
        """The nodes of the pipeline `pipe`, or none when the server cannot give or the adapter cannot read them: the page then lists the run."""
        if pipe is None:
            return []
        try:
            workflows = self._detail(pipe).get("workflows") or []
            return _nodes(workflows, self._needs(pipe["number"]) if len(workflows) > 1 else {})
        except OSError, ValueError, KeyError, TypeError, AttributeError, yaml.YAMLError:
            return []

    def _base(self, pipe: dict) -> dict:
        number = pipe["number"]
        return {
            "runId": str(number),
            "task": _task(pipe, self.keys),
            "pr": _pull(pipe),
            "commit": pipe.get("commit") or None,
            "url": f"{self.server}/repos/{self._id()}/pipeline/{number}",
            "startedAt": _iso(pipe.get("started") or pipe.get("created")),
        }

    def _active(self, pipe: dict) -> dict:
        status = _status(pipe["status"])
        children = self._steps(pipe) if status == RunStatus.RUNNING else {}
        running = [name for name, c in children.items() if _status(c["state"]) == RunStatus.RUNNING]
        return {
            **self._base(pipe),
            "status": status,
            "raw": None,
            "step": running[-1] if running else "",
            "stepStartedAt": _iso(children[running[-1]].get("started")) if running else "",
            "steps": {name: _status(c["state"]) for name, c in children.items()},
            "attempt": None,
            "failure": None,
        }

    def _details(self, pipe: dict) -> dict:
        children = self._steps(pipe) if _status(pipe["status"]) == RunStatus.FAILED else {}
        bad = next((n for n, c in children.items() if _status(c["state"]) == RunStatus.FAILED), None)
        return {
            "steps": {name: _status(c["state"]) for name, c in children.items()},
            "failure": f"step {bad} exited {children[bad].get('exit_code')}" if bad else None,
        }

    def _recent(self, pipe: dict) -> dict:
        return {
            **self._base(pipe),
            "status": _status(pipe["status"]),
            "raw": pipe["status"],
            "finishedAt": _iso(pipe.get("finished")),
            "params": {},
            "attempt": None,
            **self._details(pipe),
        }

    def _stale(self, listed: list[dict]) -> list[dict]:
        """The pipelines the Run History holds as not over that `listed` no longer names, as the server reports them now:
        one that closed while the stream or the worker was down, and left the newest listed before a read saw it. A held
        run the server no longer has, or whose number it reports under another event, is closed."""
        found, events = [], {p["number"]: p["event"] for p in listed}
        for (workflow, run_id), began in self.unsettled().items():
            number = int(run_id)
            if number not in events:
                try:
                    pipe = self._api(f"{self._id()}/pipelines/{number}")
                except FileNotFoundError:
                    events[number] = None
                except OSError:
                    logger.warning("woodpecker: pipeline %s is held unsettled and the server did not give it", number)
                    continue
                else:
                    self.seen[(number, pipe["status"])] = pipe
                    events[number] = pipe["event"]
                    found.append(pipe)
            if events[number] != workflow:
                self.emitted.close(workflow, run_id, began)
        return found

    def listing(self) -> list[dict]:
        """One workflow per pipeline event with its running pipelines and its newest closed ones, and the closing of each
        pipeline the Run History holds as not over that the newest listed no longer names or the server dropped."""
        pipes = self._api(f"{self._id()}/pipelines?perPage={PIPELINE_LIMIT}")
        pipes = [*pipes, *self._stale(pipes)]
        events = [*EVENTS, *sorted({p["event"] for p in pipes} - set(EVENTS))]
        dags = [self._workflow(name, [p for p in pipes if p["event"] == name]) for name in events]
        shut = {(p["number"], p["status"]) for p in pipes if _status(p["status"]) not in _OPEN}
        self.seen = {k: v for k, v in self.seen.items() if k in shut}
        self.needs = {n: v for n, v in self.needs.items() if n in {p["number"] for p in pipes}}
        return dags

    def _workflow(self, name: str, pipes: list[dict]) -> dict:
        active = sorted((self._active(p) for p in pipes if _status(p["status"]) in _OPEN), key=lambda r: r["startedAt"])
        closed = [p for p in pipes if _status(p["status"]) not in _OPEN]
        recent = sorted((self._recent(p) for p in closed), key=lambda r: r["finishedAt"], reverse=True)
        latest = max(active, key=lambda run: run["startedAt"]) if active else recent[0] if recent else None
        drawn = next((p for p in pipes if latest and str(p["number"]) == latest["runId"]), None)
        return {
            "name": name,
            "status": RunStatus.RUNNING if active else latest["status"] if latest else RunStatus.NOT_STARTED,
            "raw": None,
            "runId": latest["runId"] if latest else "",
            "startedAt": latest["startedAt"] if latest else "",
            "finishedAt": "" if active or not latest else latest["finishedAt"],
            "steps": self._graph(drawn),
            "schedule": [],
            "rerun": None,
            "active": active,
            "recent": recent,
        }

    def read(self) -> None:
        """List the server and emit what its workflows changed; when it cannot be read, or the Run History takes no event,
        what was emitted stays, the error shows, and the next reading emits the change again."""
        with self._reading:  # the start's read and a resync's never overlap, so the older listing never emits last
            try:
                for dag in self.listing():
                    self.emitted.emit(dag)
                self.sink.set_error(None)
            except OSError as exc:
                self.sink.set_error(str(exc))
            except (ValueError, KeyError, TypeError) as exc:  # an answer not in the shape `listing` reads
                self.sink.set_error(f"unreadable response ({type(exc).__name__}: {exc})")


class Stream:
    """The reader of Woodpecker's event stream: logs each pipeline state change once on `runs:pipelines`, for every
    repository the token lists, and asks `instance` to list again for a change of its own repository's.

    Each `woodpecker` instance holds its own, so a second instance on one server logs each change twice. Woodpecker sends a message on every step update, so one whose pipeline status and workflow states did not change is
    skipped.
    """

    def __init__(
        self,
        url: str,
        log: EventLog,
        resync: Callable[[], None],
        fetch: Callable[[str], Any] = get,
        now: Callable[[], float] = time.time,
    ) -> None:
        self.server, self.repo = _split(url)
        self.woodpecker = f"{self.server}/api"  # Woodpecker's own REST root, not this server's
        self.log, self.resync, self.fetch, self.now = log, resync, fetch, now
        self.states: OrderedDict[tuple[str, int], object] = OrderedDict()

    def handle(self, repository: str, pipeline: dict) -> None:
        """Log `pipeline` of `repository` when its status or a workflow's state changed since it was last logged."""
        key = (repository, pipeline["number"])
        flows = sorted((w["name"], w["state"]) for w in pipeline.get("workflows") or [] if w)
        if self.states.get(key) == (state := (pipeline["status"], flows)):
            return
        fields = {
            "repository": repository,
            "number": pipeline["number"],
            "event": pipeline["event"],
            "status": pipeline["status"],
            "commit": pipeline["commit"],
            "workflows": [{"name": name, "state": each} for name, each in flows],
        }
        if self.log.publish(PIPELINES, fields) is None:
            return  # not remembered, so the next message of this state logs it
        self.states[key] = state
        self.states.move_to_end(key)
        while len(self.states) > REMEMBERED:
            self.states.popitem(last=False)
        if repository == self.repo:
            self.resync()

    def catch_up(self) -> None:
        """Handle every repository's newest pipelines that are live or ended in the last `CATCH_UP_SECONDS`."""
        since = self.now() - CATCH_UP_SECONDS
        for repository in self.fetch(f"{self.woodpecker}/user/repos"):
            base = f"{self.woodpecker}/repos/{repository['id']}/pipelines"
            try:
                for pipe in self.fetch(f"{base}?perPage=50"):
                    if pipe["status"] in _LIVE or (pipe.get("finished") or 0) >= since:
                        self.handle(repository["full_name"], self.fetch(f"{base}/{pipe['number']}"))
            except OSError, ValueError, KeyError, TypeError:
                logger.exception("woodpecker: catch-up of %s", repository["full_name"])

    def read(self, lines: Iterable[str], stop: StopEvent) -> None:
        """Catch up, then handle each `data:` line of an open stream until it ends or `stop` is set."""
        # The stream is open before the catch-up reads, so a change in between waits in it.
        self.catch_up()
        self.resync()  # the page may have missed a change while not connected
        for line in lines:
            if stop.is_set():
                return
            if line.startswith("data:") and (message := json.loads(line[5:])).get("pipeline"):
                self.handle(message["repo"]["full_name"], message["pipeline"])

    def run(self, stop: StopEvent) -> None:
        """Hold the stream until `stop`, opening it again when it ends or fails."""
        while not stop.is_set():
            try:
                with httpx2.stream(
                    "GET",
                    f"{self.woodpecker}/stream/events",
                    headers=headers(),
                    timeout=STREAM_TIMEOUT,
                    follow_redirects=True,
                ) as response:
                    self.read(response.raise_for_status().iter_lines(), stop)
                logger.warning("woodpecker: the server closed the event stream")
            except (OSError, ValueError, KeyError, TypeError, httpx2.HTTPError) as exc:
                logger.warning("woodpecker: event stream: %s", exc)
            stop.wait(RECONNECT_S)  # adr-exempt: retry


def follow(url: str, runs: RunEventsSink, log: EventLog, stop: StopEvent | None = None) -> None:
    """Show the pipelines of the repository at `url` on `runs`, and hold the server's event stream (`Stream`): listed
    once now, then again for each ask the stream makes in this process and each resync signal naming the instance
    (`follow_resync`)."""
    instance = getattr(runs, "instance", None) or ""
    stop = stop or StopEvent()
    poller = Poller(runs, get, url, keys_of(runs), unsettled=lambda: unsettled(log.engine, instance))
    resync = follow_resync(log, instance, poller.read, stop)
    threading.Thread(target=poller.read, name="woodpecker-runs", daemon=True).start()
    threading.Thread(target=Stream(url, log, resync).run, args=(stop,), name="woodpecker-stream", daemon=True).start()
