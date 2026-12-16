"""The Jobs rows of the Run read model, and the events a runs instance's `state` report imports as.

`dags_of` draws each workflow row with the runs of its last day as the page's Jobs rows: the newest run is the workflow's
latest, the unsettled ones its `active` runs, and its failed and closed ones the newest of the last day.
`report_entries` is the one-time import of a report's workflows: the entries that fold to those rows.
"""

from collections.abc import Iterable, Iterator, Mapping
from statistics import median
from typing import Any

from starpulse.board.model.feed.runs import CLOSED_SHOWN, FAILED_SHOWN
from starpulse.contracts.stamps import epoch_of, iso_utc
from starpulse.runs.model import run_events
from starpulse.runs.model.run_fold import UNSETTLED, Rows

__all__ = ["STATS_WINDOW_S", "WINDOW_S", "dags_of", "report_entries", "stats_of"]

#: How far back a workflow's failed and closed runs reach.
WINDOW_S = 24 * 3600.0
#: How far back a workflow's statistics reach.
STATS_WINDOW_S = 7 * 24 * 3600.0
_P95 = 95
_RUN_FACTS = ("task", "pr", "commit", "attempt", "failure")


def stats_of(spans: Iterable[tuple[str, str, str, float | None]]) -> dict[tuple[str, str], dict[str, Any]]:
    """The statistics of each `(instance, workflow)` over its runs in the window, each given as `(instance, workflow,
    status, seconds)`: `seconds` is how long a run that is over lasted, none while it is not or when its times are not known.
    The median is of those durations and the 95th percentile the nearest rank; the failure share is of the runs that are over."""
    held: dict[tuple[str, str], list[tuple[str, float | None]]] = {}
    for instance, workflow, status, seconds in spans:
        held.setdefault((instance, workflow), []).append((status, seconds))
    return {key: _stats(runs) for key, runs in held.items()}


def _stats(runs: list[tuple[str, float | None]]) -> dict[str, Any]:
    lasted = sorted(seconds for _, seconds in runs if seconds is not None)
    over = [status for status, _ in runs if status not in UNSETTLED]
    return {
        "runs": len(runs),
        "hours": sum(lasted) / 3600,
        "medianSeconds": median(lasted) if lasted else None,
        "p95Seconds": lasted[-(-_P95 * len(lasted) // 100) - 1] if lasted else None,
        "failureShare": over.count("failed") / len(over) if over else None,
    }


def dags_of(
    rows: Rows, now: float, stats: Mapping[tuple[str, str], dict[str, Any]] | None = None
) -> list[dict[str, Any]]:
    """Each workflow of `rows` as the page draws it, named `<instance>/<workflow>`, in the order the rows are held,
    with its `stats` (`stats_of`) when it has any."""
    held: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for (instance, workflow, run_id), run in rows.runs.items():
        held.setdefault((instance, workflow), []).append({**run, "run_id": run_id})
    return [_dag(*key, flow, held.get(key, []), now, (stats or {}).get(key)) for key, flow in rows.workflows.items()]


def _dag(
    instance: str,
    workflow: str,
    flow: Mapping[str, Any],
    runs: list[dict[str, Any]],
    now: float,
    stats: dict[str, Any] | None,
) -> dict[str, Any]:
    oldest_first = sorted(runs, key=lambda run: run["started_at"] or 0.0)
    latest = oldest_first[-1] if oldest_first else None
    floor = now - WINDOW_S
    recent = [run for run in reversed(oldest_first) if (run["finished_at"] or run["started_at"] or 0.0) >= floor]
    active = [run for run in oldest_first if run["status"] in UNSETTLED]
    failed = [_recent(run) for run in recent if run["status"] == "failed"][:FAILED_SHOWN]
    closed = [_recent(run) for run in recent if run["status"] not in UNSETTLED][:CLOSED_SHOWN]
    return {
        "name": f"{instance}/{workflow}",
        "status": latest["status"] if latest else "not_started",
        **({"raw": latest["raw"]} if latest and latest["raw"] else {}),
        "runId": latest["run_id"] if latest else "",
        "startUrl": flow["start_url"],
        "startedAt": _stamp(latest["started_at"] if latest else None),
        "finishedAt": _stamp(latest["finished_at"] if latest else None),
        "steps": [_step(name, fact) for name, fact in latest["steps"].items()] if latest else [],
        "schedule": flow["schedule"],
        "stats": stats,
        "rerun": flow["rerun"],
        **({"pool": f"{instance}/{flow['pool']}"} if flow["pool"] else {}),
        **({"active": [_active(run) for run in active]} if active else {}),
        **({"failed": failed} if failed else {}),
        **({"closed": closed} if closed else {}),
    }


def _stamp(at: float | None) -> str:
    return iso_utc(at) if at is not None else ""


def _step(name: str, fact: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "name": name,
        "depends": fact["depends"],
        "status": fact["status"],
        **({"raw": fact["raw"]} if fact.get("raw") else {}),
        "kind": None,
        "precondition": None,
        "lock": None,
        "last": [],
    }


def _facts(run: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "runId": run["run_id"],
        "url": run["url"] or "",
        "status": run["status"],
        **({"raw": run["raw"]} if run["raw"] else {}),
        "startedAt": _stamp(run["started_at"]),
        "steps": {name: fact["status"] for name, fact in run["steps"].items()},
        "task": run["task"],
        "pr": run["pr"],
        "commit": run["commit_sha"],
        "attempt": run["attempt"],
        "failure": run["failure"],
    }


def _active(run: Mapping[str, Any]) -> dict[str, Any]:
    """A run that is not over: the step it entered last among those running, which the entries' start times order."""
    entered = max(
        (
            (fact["started_at"] or "", at, name)
            for at, (name, fact) in enumerate(run["steps"].items())
            if fact["status"] == "running"
        ),
        default=("", 0, ""),
    )
    return {**_facts(run), "step": entered[2], "stepStartedAt": entered[0]}


def _recent(run: Mapping[str, Any]) -> dict[str, Any]:
    return {**_facts(run), "finishedAt": _stamp(run["finished_at"]), "params": run["params"] or {}}


def report_entries(instance: str, dags: list[dict[str, Any]], start_url: str, now: float) -> list[dict[str, Any]]:
    """The `runs:events` entries of `instance`'s report `dags`, in the order that folds to the rows the report drew:
    each workflow is declared, and each run it names (its latest, its active and its recent ones, one run once) starts,
    moves its steps and, when it is over, ends. `now` times a run the report gives no time."""
    return [entry for dag in dags for entry in _dag_entries(instance, dag, start_url, now)]


def _dag_entries(instance: str, dag: Mapping[str, Any], start_url: str, now: float) -> Iterator[dict[str, Any]]:
    name = dag["name"]
    yield run_events.entry(
        "WorkflowDeclared",
        name,
        None,
        None,
        now=now,
        instance=instance,
        facts={
            "schedule": dag["schedule"],
            "pool": dag.get("pool") or "",
            "rerun": dag.get("rerun"),
            "start_url": start_url,
        },
    )
    runs: dict[str, dict[str, Any]] = {}
    if dag["runId"]:
        steps = {step["name"]: step for step in dag["steps"]}
        runs[dag["runId"]] = {
            **{k: v for k, v in dag.items() if k in ("raw", "startedAt", "finishedAt", "status")},
            "steps": steps,
        }
    for run in (*(dag.get("recent") or ()), *(dag.get("active") or ())):
        held = runs.get(run["runId"], {})
        steps = {n: {"status": s} for n, s in run["steps"].items()}
        runs[run["runId"]] = {
            **held,
            **{k: v for k, v in run.items() if v not in (None, "")},
            "steps": {**steps, **held.get("steps", {})},
        }
    for run_id, run in runs.items():
        yield from _run_entries(instance, name, run_id, run, now)


def _run_entries(
    instance: str, workflow: str, run_id: str, run: Mapping[str, Any], now: float
) -> Iterator[dict[str, Any]]:
    started = (
        epoch_of(run["startedAt"])
        if run.get("startedAt")
        else epoch_of(run["finishedAt"])
        if run.get("finishedAt")
        else now
    )
    over = run["status"] not in UNSETTLED
    facts = {
        **{fact: run.get(fact) for fact in (*_RUN_FACTS, "url", "params")},
        "raw": run.get("raw"),
    }
    yield run_events.entry(
        "StepStarted",
        workflow,
        run_id,
        "running" if over else run["status"],
        now=started,
        instance=instance,
        facts=facts,
    )
    ended = epoch_of(run["finishedAt"]) if run.get("finishedAt") else started
    for step, fact in run["steps"].items():
        when = (
            epoch_of(run["stepStartedAt"])
            if fact["status"] == "running" and step == run.get("step") and run.get("stepStartedAt")
            else started
        )
        yield run_events.entry(
            "StepFinished" if fact["status"] not in UNSETTLED else "StepStarted",
            workflow,
            run_id,
            fact["status"],
            now=ended if fact["status"] not in UNSETTLED else when,
            step=step,
            depends=fact.get("depends"),
            instance=instance,
            facts={"raw": fact.get("raw")},
        )
    if over:
        yield run_events.entry(
            "StepFinished", workflow, run_id, run["status"], now=ended, instance=instance, facts=facts
        )
