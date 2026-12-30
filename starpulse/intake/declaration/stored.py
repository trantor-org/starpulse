"""The machine events adapters write, and the `data` fields each keeps.

The CloudEvents ingest and the intake receiver store only declared fields and drop the rest, so a change that stores a
new field declares it here with its reader. A dotted field (`alerts.labels`) narrows inside one. A machine an adapter
feeds keeps its own fields, any other `SHARED`, and both the fields its guards name.
`tests/unit/intake/test_adapter_declarations.py` fails a machine of the repository that is neither named here nor
declares `writers:`.
"""

from collections.abc import Mapping

from starpulse.intake.declaration import Kept

__all__ = ["FIELDS", "SHARED", "STORED"]

#: The fields every machine's events keep, whoever feeds it.
_EVERY: Kept = {"reason": "a rule's `event` test and message: why the event happened, cut at `REASON_CAP`"}

#: The fields StarPulse reads from an event of any machine, which the ingest keeps on a machine no adapter feeds.
SHARED: Kept = {
    **_EVERY,
    "sha": "the history store: the commit on the event's row",
    "depth": "the write rules: how many policy actions led to the event",
    "verdict": "the task actor: the outcome of a delivery run",
    "unpushed": "the task actor: a delivery run that ended with a commit unpushed holds Review",
    "repository": "the pull request store: a phase machine's PUSHED moves only that repository's pull request",
}

#: Each adapter to the machines it feeds, and each machine to the `data` fields its events store with their readers.
STORED: dict[str, dict[str, Kept]] = {
    "github": {
        "pull-request": {
            "repository": "the pull request record: the repository a fact is about",
            "pull_request": "the pull request record: its number",
            "key": "the head or suite a fact is about, and the event's identity",
            "unresolved": "THREADS_CHANGED: the count a task's review gate reads",
            "branch": "PUSHED: the head branch the verdict record keeps",
            "settled": "CHECKS_FAILED: whether every required check has finished, which the verdict record keeps",
            "failed": "CHECKS_FAILED: the required checks failed so far, which `[bridge] quiet_checks` reads",
            "draft": "a checks verdict: it judges a draft head, so the verdict record keeps it as `draft_checks`",
        },
        "pr-checks": {
            "repository": "the pull request store: the repository a check is about",
            "pr": "the pull request store: its number",
            "sha": "the pull request store: the head a check or head verdict is for",
            "name": "CHECK_REPORTED: the check's name",
            "state": "CHECK_REPORTED and the head verdict: the check's or the head's verdict",
            "required": "CHECK_REPORTED: whether the base requires the check; the head verdict: the required names",
            "unfinished": "the head verdict: the required checks not yet passed",
            "check": "a refailed head verdict: the check that failed again, which a rule tests",
            "at": "a refailed head verdict: when it failed, which the wake line names",
        },
        "ci-job": {
            "runner": "the job's runner",
            "repository": "the pull request store: the job's repository",
            "sha": "the commit the run validated",
            "head_sha": "the pull request store: the head the job's result is set on",
            "pr": "the pull request store: its number",
            "run_id": "the job's identity",
            "run_attempt": "the job's identity",
            "workflow": "the job's workflow",
            "job": "the pull request store: the job's check result",
        },
    },
    "deploy": {"deploy": {"sha": "APPLIED: the commit the component was applied at, which the apply gate reads"}},
    "job": {"job": {}},
    "claude_code": {
        "harness": {
            "session": "the task actor: the session a start or an end names",
            "background_tasks": "the harness settle: the shell commands the session still runs",
            "blocked": "the task actor: a settle of a turn a Stop hook kept going",
        }
    },
    "grafana": {
        "alert": {
            "severity": "the alert's severity in the bridge",
            "fingerprint": "the series that keeps an alert firing",
            "summary": "the alert's line in a notice",
        },
        "alert-notice": {
            "status": "alert investigation: firing or resolved",
            "groupKey": "alert investigation: the run id's digest and resolve matching",
            "alerts.status": "alert investigation: which alerts fire",
            "alerts.labels": "alert investigation: the alert's name, severity and routing",
            "alerts.annotations": "alert investigation: the description, summary and owner-task body",
            "alerts.startsAt": "alert investigation: when each alert began",
            "alerts.fingerprint": "alert investigation: the series a resolve matches",
            "alerts.generatorURL": "alert investigation: the run's link to the rule",
        },
    },
}

#: Each machine an adapter feeds to the fields its events keep.
FIELDS: Mapping[str, Kept] = {
    machine: {**fields, **_EVERY} for machines in STORED.values() for machine, fields in machines.items()
}
