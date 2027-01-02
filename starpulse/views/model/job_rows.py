"""A job as the jobs reads and their stream send it: what its row draws of its runs."""

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

from starpulse.contracts.values.store_values import JobPhase, RunStatus

_SHORT_COMMIT = 7
_PHASES = {
    RunStatus.QUEUED: JobPhase.QUEUED,
    RunStatus.FAILED: JobPhase.FAILED,
    RunStatus.ABORTED: JobPhase.FAILED,
    RunStatus.NOT_STARTED: JobPhase.IDLE,
}


def _joined(*parts: Any) -> str:
    return " · ".join(str(part) for part in parts if part)


def _epoch(stamp: str) -> float | None:
    """The epoch seconds of an ISO 8601 `stamp`; none for an empty or unreadable one."""
    try:
        at = datetime.fromisoformat(stamp)
    except ValueError:
        return None
    return at.replace(tzinfo=at.tzinfo or UTC).timestamp()


def _step(run: Mapping[str, Any]) -> str | None:
    """The step a live run is in, or the first step a closed run failed at."""
    return (
        run["step"]
        if "step" in run
        else next((name for name, status in run["steps"].items() if status == RunStatus.FAILED), None)
    )


def _run_line(run: Mapping[str, Any]) -> str:
    """What a job says about a run an engine tracks per task: empty when the run names no task, attempt or failure."""
    if not (run.get("task") or run.get("attempt") or run.get("failure")):
        return ""
    attempt = run.get("attempt")
    return _joined(run.get("task"), _step(run), attempt and f"attempt {attempt}", run.get("failure"))


def _run_note(job: Mapping[str, Any]) -> str:
    """The line a job's row carries in place of its schedule: the run it is in (one on a step first, then how many others
    run), else its newest failed run; empty when it has neither to tell."""
    runs = job.get("active") or []
    run = next((run for run in runs if run.get("step")), runs[0] if runs else None)
    live = run and _run_line(run)
    if live:
        return f"{live} · +{len(runs) - 1} more" if len(runs) > 1 else live
    gone = _run_line(job["failed"][0]) if job.get("failed") else ""
    return f"failed {gone}" if gone else ""


def _run(run: Mapping[str, Any], ended: float | None, live: bool) -> dict[str, Any]:
    pr, attempt = run.get("pr"), run.get("attempt")
    line = _joined(
        run.get("task"),
        pr and f"#{pr}",
        (run.get("commit") or "")[:_SHORT_COMMIT],
        _step(run),
        attempt and f"attempt {attempt}",
        run.get("failure"),
    )
    return {
        "id": run.get("id"),
        "key": run["runId"],
        "status": run["status"],
        "line": line,
        "url": run.get("url") or "",
        "live": live,
        "startedAt": _epoch(run["startedAt"]),
        "endedAt": ended,
    }


def _runs(job: Mapping[str, Any]) -> list[dict[str, Any]]:
    """A job's runs: the live ones first, then its closed ones, its older failed runs among them, newest first, each once."""
    closed = job.get("closed") or []
    older = [run for run in job.get("failed") or [] if all(run["runId"] != other["runId"] for other in closed)]
    gone = sorted([*closed, *older], key=lambda run: run["finishedAt"], reverse=True)
    return [
        *(_run(run, None, True) for run in job.get("active") or []),
        *(_run(run, _epoch(run["finishedAt"]), False) for run in gone),
    ]


def _homes(domains: Sequence[Mapping[str, Any]]) -> dict[str, tuple[str, str | None]]:
    """Each job's domain and the process package of its domain it belongs to (`Other` when the domain packages processes
    but omits it, none when it has none)."""
    homes: dict[str, tuple[str, str | None]] = {}
    for domain in domains:
        processes = domain.get("processes") or []
        for process in processes:
            for job in process["dags"]:
                homes[job["name"]] = (domain["name"], process["name"])
        for job in domain["dags"]:
            if not processes or job["name"] not in homes:
                homes[job["name"]] = (domain["name"], "Other" if processes else None)
    return homes


def job_item(job: Mapping[str, Any]) -> dict[str, Any]:
    """`job` with what its row draws of its runs, as `JobItem` holds it."""
    run = (job.get("active") or [None])[0]
    return {
        **job,
        "phase": JobPhase.RUNNING
        if run or job["status"] == RunStatus.RUNNING
        else _PHASES.get(job["status"], JobPhase.OK),
        "note": _run_note(job),
        "stepStatus": {
            step["name"]: (run["steps"].get(step["name"]) if run else None) or step["status"] for step in job["steps"]
        },
        "step": run.get("step", "") if run else "",
        "runStartedAt": (run or job)["startedAt"],
    }


def job_body(job: Mapping[str, Any]) -> dict[str, Any]:
    """`job_item` with its `runs`, as `JobBody` holds them."""
    return {**job_item(job), "runs": _runs(job)}


def _row(job: Mapping[str, Any], homes: Mapping[str, tuple[str, str | None]]) -> dict[str, Any]:
    domain, process = homes.get(job["name"], ("Other", None))
    item = job_item(job)
    return {
        "id": job.get("id"),
        "name": job["name"],
        "domain": domain,
        "process": process,
        "group": job["name"].partition("/")[0],
        "phase": item["phase"],
        "note": item["note"],
        "steps": item["stepStatus"],
        "startedAt": _epoch(item["runStartedAt"]) or 0,
        "finishedAt": _epoch(job["finishedAt"]) or 0,
        "step": item["step"],
        "facts": {
            "schedule": ", ".join(job["schedule"]) or "manual",
            "runCount": job["runCount"],
            "failureShare": job["failureShare"],
            "rerun": job.get("rerun"),
        },
        "job": item,
    }


def job_rows(jobs: Sequence[Mapping[str, Any]], domains: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """`jobs` as one row each, in the order given. A row holds only what its own job says, its group being the adapter
    instance that lists it (the name's part before the `/`), so a change of one job changes no other row."""
    homes = _homes(domains)
    return [_row(job, homes) for job in jobs]
