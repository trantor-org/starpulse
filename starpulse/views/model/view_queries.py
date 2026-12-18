"""The view query catalogue: the query handlers a Template names, each turning a View's read-model rows into its View model."""

import re
from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

_MILESTONE = re.compile(r"^m-(\d+)")
_ID = re.compile(r"^(.*?)(\d+(?:\.\d+)*)$")

#: A Task's drawn fields, an empty one left out.
Card = Mapping[str, Any]


def milestone_order(milestone: str | None) -> int:
    """The number in a key like `m-76`; none sorts below every one."""
    if not milestone:
        return -1
    found = _MILESTONE.match(milestone)
    return int(found[1]) if found else 0


def id_order(task: str) -> tuple[str, list[int]]:
    """A Task's id by prefix and number, subtask numbers part by part."""
    found = _ID.match(task)
    return (found[1], [int(part) for part in found[2].split(".")]) if found else (task, [])


def _entry_order(card: Card) -> tuple[float, str, list[int]]:
    """When the Card entered its lane, then its id by `id_order`."""
    return card["entered"], *id_order(card["id"])


def group_by_state(tasks: Sequence[Card], states: Sequence[tuple[str, str]]) -> tuple[list[dict], list[Card]]:
    """`tasks` as one column for each `(state, label)` of `states`, in that order, counting its Cards and stacking them by
    milestone (the newest milestone first, none last; in a stack the last entered first), and the Tasks no column draws."""
    held: dict[str, list[Card]] = {state: [] for state, _ in states}
    off: list[Card] = []
    for task in tasks:
        held.get(task["state"], off).append(task)
    columns = []
    for state, label in states:
        stacks: dict[str | None, list[Card]] = {}
        for card in sorted(held[state], key=_entry_order, reverse=True):
            stacks.setdefault(card.get("milestone"), []).append(card)
        columns.append(
            {
                "state": state,
                "label": label,
                "count": len(held[state]),
                "stacks": [
                    {"milestone": milestone, "cards": stacks[milestone]}
                    for milestone in sorted(stacks, key=milestone_order, reverse=True)
                ],
            }
        )
    return columns, off


_SHORT_COMMIT = 7
_PHASES = {"queued": "queued", "failed": "failed", "aborted": "failed", "not_started": "idle"}
_STATS = ("runs", "hours", "medianSeconds", "p95Seconds", "failureShare")
_LIVE = ("running", "queued")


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
        else next((name for name, status in run["steps"].items() if status == "failed"), None)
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


def job_body(job: Mapping[str, Any]) -> dict[str, Any]:
    """`job` with its `phase`, `note`, `stepStatus` and `runs`, as `JobBody` holds them."""
    run = (job.get("active") or [None])[0]
    return {
        **job,
        "phase": "running" if run or job["status"] == "running" else _PHASES.get(job["status"], "ok"),
        "note": _run_note(job),
        "stepStatus": {
            step["name"]: (run["steps"].get(step["name"]) if run else None) or step["status"] for step in job["steps"]
        },
        "runs": _runs(job),
    }


def _row(
    job: Mapping[str, Any], homes: Mapping[str, tuple[str, str | None]], week: Mapping[str, Any]
) -> dict[str, Any]:
    domain, process = homes.get(job["name"], ("Other", None))
    run = (job.get("active") or [None])[0]
    stats = week.get(job["name"]) or {}
    body = job_body(job)
    return {
        "name": job["name"],
        "domain": domain,
        "process": process,
        "group": job["name"].partition("/")[0],
        "phase": body["phase"],
        "note": body["note"],
        "steps": body["stepStatus"],
        "startedAt": _epoch((run or job)["startedAt"]) or 0,
        "finishedAt": _epoch(job["finishedAt"]) or 0,
        "step": run.get("step", "") if run else "",
        "facts": {
            "schedule": ", ".join(job["schedule"]) or "manual",
            **{name: stats.get(name) for name in _STATS},
            "rerun": job.get("rerun"),
        },
        "runs": body["runs"],
        "job": body,
    }


def job_rows(
    jobs: Sequence[Mapping[str, Any]], domains: Sequence[Mapping[str, Any]], week: Mapping[str, Any]
) -> list[dict[str, Any]]:
    """`jobs` as one row each, in the order given, the facts of a row holding its job's statistics from `week`, by name. A
    row holds only what its own job and its own week say, its group being the adapter instance that lists it (the name's
    part before the `/`), so a change of one job changes no other row."""
    homes = _homes(domains)
    return [_row(job, homes, week) for job in jobs]


def jobs_derived(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """What the Jobs model derives from every row: the two panes, each ordered by group then name (Processing holds the
    jobs with a run in flight, the one that began first on top of its group and a queued job last, and Idle every other
    job; a pane draws a caption for its group wherever it changes), the jobs in each domain in the order each first shows,
    and the run hours, most first. The page derives them again from the rows a change leaves it (`jobsDerived`)."""
    by_name = lambda row: (row["group"], row["name"].casefold(), row["name"])  # noqa: E731 - a sort key
    live = sorted(
        (row for row in rows if row["phase"] in _LIVE),
        key=lambda row: (row["group"], row["phase"] == "queued", row["startedAt"], row["name"].casefold(), row["name"]),
    )
    idle = sorted((row for row in rows if row["phase"] not in _LIVE), key=by_name)
    hours = sorted(
        ((row["name"], row["facts"]["hours"]) for row in rows if row["facts"]["hours"]),
        key=lambda spent: (-spent[1], spent[0]),
    )
    return {
        "panes": {"processing": [row["name"] for row in live], "idle": [row["name"] for row in idle]},
        "domainCounts": [
            {"domain": domain, "count": count} for domain, count in Counter(row["domain"] for row in rows).items()
        ],
        "runHours": [{"name": name, "hours": spent} for name, spent in hours],
    }


def list_jobs(
    jobs: Sequence[Mapping[str, Any]], domains: Sequence[Mapping[str, Any]], week: Mapping[str, Any]
) -> dict[str, Any]:
    """`jobs` as `job_rows` with their `week` and what `jobs_derived` makes of them."""
    rows = job_rows(jobs, domains, week)
    return {"rows": rows, **jobs_derived(rows)}
