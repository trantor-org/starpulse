"""The Jobs rows of the Run read model, and the events a runs instance's `state` report imports as.

`dags_of` draws each workflow row with the runs of its last day as the page's Jobs rows: the newest run is the workflow's
latest, the unsettled ones its `active` runs, and its failed and closed ones the newest of the last day.
`report_entries` is the one-time import of a report's workflows: the entries that fold to those rows.
"""

from collections.abc import Iterator, Mapping
from typing import Any

from starpulse.contracts.values.store_values import RunStatus
from starpulse.event_log.schema.stamps import epoch_of, iso_utc
from starpulse.runs.model import run_events
from starpulse.runs.model.rows import UNSETTLED, Rows

#: How many of a workflow's newest failed runs the page draws.
FAILED_SHOWN = 10
#: How many of a workflow's newest closed runs, of any status, the page draws.
CLOSED_SHOWN = 8

__all__ = ["CLOSED_SHOWN", "FAILED_SHOWN", "WINDOW_S", "dags_of", "p95_of", "recent_of", "report_entries"]

#: How far back a workflow's failed and closed runs, its run count and its durations reach.
WINDOW_S = 24 * 3600.0
_P95 = 95
_RUN_FACTS = ("task", "pr", "commit", "attempt", "failure")


def p95_of(seconds: list[float]) -> float | None:
    """The 95th percentile of `seconds` by nearest rank; None of none."""
    return sorted(seconds)[-(-_P95 * len(seconds) // 100) - 1] if seconds else None


def recent_of(rows: Rows, now: float) -> Rows:
    """`rows` without the workflows holding neither a run in flight nor one of the day to `now`."""
    floor = now - WINDOW_S
    held = {
        (instance, workflow)
        for (instance, workflow, _), run in rows.runs.items()
        if run["status"] in UNSETTLED or (run["finished_on"] or run["started_on"] or 0.0) >= floor
    }
    return Rows(rows.runs, {key: flow for key, flow in rows.workflows.items() if key in held})


def dags_of(rows: Rows, now: float) -> list[dict[str, Any]]:
    """Each workflow of `rows` as the page draws it, named `<instance>/<workflow>`, in the order the rows are held."""
    held: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for (instance, workflow, run_id), run in rows.runs.items():
        held.setdefault((instance, workflow), []).append({**run, "run_id": run_id})
    return [_dag(*key, flow, held.get(key, []), now) for key, flow in rows.workflows.items()]


def _dag(
    instance: str,
    workflow: str,
    flow: Mapping[str, Any],
    runs: list[dict[str, Any]],
    now: float,
) -> dict[str, Any]:
    oldest_first = sorted(runs, key=lambda run: run["started_on"] or 0.0)
    latest = oldest_first[-1] if oldest_first else None
    floor = now - WINDOW_S
    recent = [run for run in reversed(oldest_first) if (run["finished_on"] or run["started_on"] or 0.0) >= floor]
    # running ones first: a row and its detail describe the first, and a run queued earlier has nothing to show
    active = sorted(
        (run for run in oldest_first if run["status"] in UNSETTLED), key=lambda run: run["status"] != RunStatus.RUNNING
    )
    failed = [_recent(run) for run in recent if run["status"] == RunStatus.FAILED][:FAILED_SHOWN]
    closed = [_recent(run) for run in recent if run["status"] not in UNSETTLED][:CLOSED_SHOWN]
    return {
        **_identified(flow),
        "name": f"{instance}/{workflow}",
        "status": latest["status"] if latest else RunStatus.NOT_STARTED,
        **({"raw": latest["raw"]} if latest and latest["raw"] else {}),
        "runId": latest["run_id"] if latest else "",
        "startUrl": flow["start_url"],
        "startedAt": _stamp(latest["started_on"] if latest else None),
        "finishedAt": _stamp(latest["finished_on"] if latest else None),
        "steps": [_step(name, fact) for name, fact in latest["steps"].items()] if latest else [],
        "schedule": flow["schedule"],
        "rerun": flow["rerun"],
        **({"pool": f"{instance}/{flow['pool']}"} if flow["pool"] else {}),
        **({"active": [_active(run) for run in active]} if active else {}),
        **({"failed": failed} if failed else {}),
        **({"closed": closed} if closed else {}),
    }


def _identified(row: Mapping[str, Any]) -> dict[str, str]:
    """The `id` of a stored `row`; none for a folded row not yet stored."""
    return {"id": row["id"]} if "id" in row else {}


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
        **_identified(run),
        "runId": run["run_id"],
        "url": run["url"] or "",
        "status": run["status"],
        **({"raw": run["raw"]} if run["raw"] else {}),
        "startedAt": _stamp(run["started_on"]),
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
            if fact["status"] == RunStatus.RUNNING
        ),
        default=("", 0, ""),
    )
    return {**_facts(run), "step": entered[2], "stepStartedAt": entered[0]}


def _recent(run: Mapping[str, Any]) -> dict[str, Any]:
    return {**_facts(run), "finishedAt": _stamp(run["finished_on"]), "params": run["params"] or {}}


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
        RunStatus.RUNNING if over else run["status"],
        now=started,
        instance=instance,
        facts=facts,
    )
    ended = epoch_of(run["finishedAt"]) if run.get("finishedAt") else started
    for step, fact in run["steps"].items():
        entered = (
            epoch_of(run["stepStartedAt"])
            if fact["status"] == RunStatus.RUNNING and step == run.get("step") and run.get("stepStartedAt")
            else None
        )
        yield run_events.entry(
            "StepFinished" if fact["status"] not in UNSETTLED else "StepStarted",
            workflow,
            run_id,
            fact["status"],
            now=ended if fact["status"] not in UNSETTLED else entered or started,
            step=step,
            depends=fact.get("depends"),
            instance=instance,
            facts={"raw": fact.get("raw"), "started": entered},
        )
    if over:
        yield run_events.entry(
            "StepFinished", workflow, run_id, run["status"], now=ended, instance=instance, facts=facts
        )
