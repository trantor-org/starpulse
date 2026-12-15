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


def _milestone_order(milestone: str | None) -> int:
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
                    for milestone in sorted(stacks, key=_milestone_order, reverse=True)
                ],
            }
        )
    return columns, off


#: How many of the jobs that finished last the Just finished group holds, and its caption.
_FRESH = 5
_FRESH_GROUP = f"Just finished · latest {_FRESH}"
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


def _homes(domains: Sequence[Mapping[str, Any]]) -> dict[str, tuple[str, str | None, int]]:
    """Each job's domain, the process package of its domain it belongs to (`Other` when the domain packages processes but
    omits it, none when it has none) and its rank: domain order, then process order, then list order."""
    homes: dict[str, tuple[str, str | None, int]] = {}
    for domain in domains:
        processes = domain.get("processes") or []
        for process in processes:
            for job in process["dags"]:
                homes[job["name"]] = (domain["name"], process["name"], len(homes))
        for job in domain["dags"]:
            if not processes or job["name"] not in homes:
                homes[job["name"]] = (domain["name"], "Other" if processes else None, len(homes))
    return homes


def _row(job: Mapping[str, Any], homes: Mapping[str, tuple[str, str | None, int]]) -> dict[str, Any]:
    domain, process, rank = homes.get(job["name"], ("Other", None, 10**9))
    run = (job.get("active") or [None])[0]
    stats = job.get("stats") or {}
    return {
        "name": job["name"],
        "domain": domain,
        "process": process,
        "rank": rank,
        "phase": "running" if run or job["status"] == "running" else _PHASES.get(job["status"], "ok"),
        "note": _run_note(job),
        "steps": {
            step["name"]: (run["steps"].get(step["name"]) if run else None) or step["status"] for step in job["steps"]
        },
        "startedAt": _epoch((run or job)["startedAt"]) or 0,
        "finishedAt": _epoch(job["finishedAt"]) or 0,
        "step": run.get("step", "") if run else "",
        "facts": {
            "schedule": ", ".join(job["schedule"]) or "manual",
            **{name: stats.get(name) for name in _STATS},
            "rerun": job.get("rerun"),
        },
        "runs": _runs(job),
        "job": job,
    }


def list_jobs(jobs: Sequence[Mapping[str, Any]], domains: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """`jobs` as one row each, in the order given, with their two panes: Processing holds the jobs with a run in flight, the
    one that began first on top and a queued job last, and Idle every other job, the latest `_FRESH` to finish first
    (newest first, under their own group) and then the catalog order (domain, process, name). A row names its
    group, which a pane draws a caption for wherever it changes."""
    homes = _homes(domains)
    rows = [_row(job, homes) for job in jobs]
    catalog = lambda row: (row["rank"], row["name"].casefold(), row["name"])  # noqa: E731 - a sort key
    live = sorted(
        (row for row in rows if row["phase"] in _LIVE),
        key=lambda row: (row["phase"] == "queued", row["startedAt"], *catalog(row)),
    )
    rest = sorted((row for row in rows if row["phase"] not in _LIVE), key=catalog)
    fresh = sorted((row for row in rest if row["finishedAt"] > 0), key=lambda row: (-row["finishedAt"], *catalog(row)))[
        :_FRESH
    ]
    latest = {row["name"] for row in fresh}
    idle = [*fresh, *(row for row in rest if row["name"] not in latest)]
    for row in rows:
        row["group"] = _FRESH_GROUP if row["name"] in latest else row["domain"]
    hours = sorted(
        ((row["name"], row["facts"]["hours"]) for row in rows if row["facts"]["hours"]),
        key=lambda spent: (-spent[1], spent[0]),
    )
    return {
        "rows": [{name: value for name, value in row.items() if name != "rank"} for row in rows],
        "panes": {"processing": [row["name"] for row in live], "idle": [row["name"] for row in idle]},
        "domainCounts": [
            {"domain": domain, "count": count} for domain, count in Counter(row["domain"] for row in rows).items()
        ],
        "runHours": [{"name": name, "hours": spent} for name, spent in hours],
    }
