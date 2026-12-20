"""The machine events adapters write, and the `data` fields each keeps.

A machine an adapter feeds stores only the fields its adapter declares: the CloudEvents ingest refuses an event whose
`data` holds another, so a change that stores a new field fails until the adapter declares it, with its reader. A machine
named by no adapter is written in-process (the task actor, hooks, an agent's `event emit`) and checks nothing here;
`tests/unit/intake/test_adapter_declarations.py` fails a machine of the repository that is in neither list.
"""

from collections.abc import Mapping

from starpulse.intake.declaration import Kept

__all__ = ["FIELDS", "STORED"]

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
        },
        "pr-checks": {
            "repository": "the pull request store: the repository a check is about",
            "pr": "the pull request store: its number",
            "sha": "the pull request store: the head a check or head verdict is for",
            "name": "CHECK_REPORTED: the check's name",
            "state": "CHECK_REPORTED and the head verdict: the check's or the head's verdict",
            "required": "CHECK_REPORTED: whether the base requires the check; the head verdict: the required names",
            "unfinished": "the head verdict: the required checks not yet passed",
            "check": "a refailed head verdict: the check that failed again",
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
        }
    },
    "grafana": {
        "alert": {
            "severity": "the alert's severity in the bridge",
            "fingerprint": "the series that keeps an alert firing",
            "summary": "the alert's line in a notice",
        },
        "alert-notice": {
            "receiver": "alert investigation: the contact point",
            "status": "alert investigation: firing or resolved",
            "alerts": "alert investigation: each alert's labels, annotations and fingerprint; a whole payload, to narrow on its own",
            "groupLabels": "alert investigation: the rule group",
            "commonLabels": "alert investigation: the labels the alerts share",
            "commonAnnotations": "alert investigation: the annotations the alerts share",
            "externalURL": "alert investigation: the Grafana the notice came from",
            "version": "alert investigation: the webhook's version",
            "appVersion": "unread: Grafana 13 sends it, and an undeclared field refuses the whole notice",
            "groupKey": "alert investigation: the notice's group",
            "truncatedAlerts": "alert investigation: how many alerts the notice left out",
            "orgId": "alert investigation: the Grafana organisation",
            "title": "alert investigation: the notice's title",
            "state": "alert investigation: the notice's state",
            "message": "alert investigation: the rendered message; a whole payload, to narrow on its own",
        },
    },
}

#: Each machine an adapter feeds to the fields it declares for it.
FIELDS: Mapping[str, Kept] = {machine: fields for machines in STORED.values() for machine, fields in machines.items()}
