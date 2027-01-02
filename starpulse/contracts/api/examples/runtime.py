"""The examples of the server's own reads and writes (settings, sessions, the scheduler, jobs, intake and refusals),
by schema name."""

from typing import Any

from starpulse.contracts.api.examples import samples as s
from starpulse.contracts.sessions.account_pick import AccountRule, OutOfUsage
from starpulse.contracts.values.state_values import Lane, Role
from starpulse.contracts.values.store_values import (
    Ability,
    AccountState,
    CheckStatus,
    Dimension,
    JobPhase,
    RunStatus,
    SessionReport,
    SessionState,
)
from starpulse.contracts.values.task_values import EffortLevel, ModelClass

_ADMIN: dict[str, Any] = {
    "autopilot": True,
    "harness": "claude-code",
    "sessionCap": 4,
    "cpuLimit": 80,
    "quietHours": {"start": "22:00", "end": "07:00", "timezone": "UTC"},
    "timezone": "UTC",
}
_ADAPTER = {
    "id": s.ROW_ID,
    "name": "github",
    "enabled": True,
    "settings": {"repository": "example/app"},
    "etag": s.ETAG,
}

_SESSION = {
    "id": s.SESSION_ROW,
    "session": s.SESSION,
    "harness": "claude-code",
    "taskId": s.TASK_ID,
    "state": SessionState.WORKING,
    "lastTurnOn": s.UPDATED,
    "abilities": [Ability.WATCH, Ability.STOP],
}
_ACCOUNT = {
    "id": s.ROW_ID,
    "name": "primary",
    "harness": "claude-code",
    "adapter": "herdr",
    "sessionLimit": 4,
    "liveSessions": 1,
    "state": AccountState.UP,
    "abilities": [Ability.LAUNCH, Ability.WATCH, Ability.STOP],
}
_TIER = {"model": "claude-sonnet-5-6", "efforts": [EffortLevel.MEDIUM, EffortLevel.HIGH]}
_HARNESS = {
    "id": s.ROW_ID,
    "name": "claude-code",
    "label": "Claude Code",
    "sessions": True,
    "reason": None,
    "tiers": {ModelClass.STANDARD: _TIER},
}
_SCHEDULER = {
    "enabled": True,
    "harness": "claude-code",
    "dimensions": [{"name": Dimension.SESSIONS, "use": 2, "limit": 4}],
}

_JOB: dict[str, Any] = {
    "id": s.ROW_ID,
    "name": s.JOB,
    "status": RunStatus.SUCCEEDED,
    "runId": "4821",
    "startUrl": "https://ci.example.com/jobs/nightly-backup",
    "startedOn": s.CREATED,
    "finishedOn": s.ENTERED,
    "steps": [
        {
            "name": "upload",
            "depends": [],
            "status": RunStatus.SUCCEEDED,
            "kind": None,
            "precondition": None,
            "lock": None,
            "last": [RunStatus.SUCCEEDED],
        }
    ],
    "schedule": ["0 2 * * *"],
    "rerun": None,
    "phase": JobPhase.OK,
    "note": "",
    "stepStatus": {"upload": RunStatus.SUCCEEDED},
    "step": "upload",
    "runStartedOn": s.CREATED,
    "runCount": 30,
    "failureShare": 0.03,
    "runs": [
        {
            "id": s.ROW_ID,
            "key": "4821",
            "status": RunStatus.SUCCEEDED,
            "line": "upload",
            "url": "https://ci.example.com/runs/4821",
            "live": False,
            "startedOn": 1768493040,
            "endedOn": 1768498200,
        }
    ],
    "p95Seconds": 5400,
}

_ROLES = {
    Role.INITIAL: Lane.READY,
    Role.READY: Lane.READY,
    Role.WORKING: s.WORKING,
    Role.REVIEW: Lane.REVIEW,
    Role.DONE: Lane.DONE,
    "lanes": [Lane.READY, s.WORKING, Lane.REVIEW, Lane.DONE],
}

_ACCOUNT_PICK = {"rule": AccountRule.HIGH_WATER, "highWaterPercent": 90}

_JOB_ITEM = {name: value for name, value in _JOB.items() if name not in ("runs", "p95Seconds")}
_JOBS = {
    "nextPageToken": "",
    "totalSize": 1,
    "position": s.POSITION,
    "workflows": [s.JOB],
    "tied": [],
    "error": None,
    "domains": [{"name": "Operations", "dags": [{"name": s.JOB}]}],
    "cues": [],
    "pools": [{"name": "default", "cap": 4, "running": 1, "queued": 0}],
}
VIEWS: dict[str, dict[str, Any]] = {
    "JobBodyV1": {"BASIC": _JOB_ITEM, "FULL": _JOB},
    "JobsV1": {"BASIC": {"jobs": [_JOB_ITEM], **_JOBS}, "FULL": {"jobs": [_JOB], **_JOBS}},
    "HarnessModelsV1": {
        view: {"models": [model], "nextPageToken": "", "totalSize": 1}
        for view, model in (
            ("BASIC", {"name": "Grok 4.7", "model": "grok-4.7-medium"}),
            (
                "FULL",
                {
                    "name": "Grok 4.7",
                    "model": "grok-4.7-medium",
                    "models": {"medium": "grok-4.7-medium", "high": "grok-4.7-high"},
                },
            ),
        )
    },
}

BODIES: dict[str, Any] = {
    "AdminV1": _ADMIN | {"etag": s.ETAG},
    "Admin": {"sessionCap": 4, "cpuLimit": 80},
    "AccountPickV1": _ACCOUNT_PICK | {"target": "", "outOfUsage": OutOfUsage.SWITCH, "etag": s.ETAG},
    "AccountPick": _ACCOUNT_PICK,
    "AdapterConfigV1": _ADAPTER,
    "AdapterConfigsV1": {"adapters": [_ADAPTER], "total": 1},
    "AdapterDocument": {"enabled": True, "settings": {"repository": "example/app"}},
    "Accepted": {"accepted": True},
    "SessionV1": _SESSION,
    "SessionsV1": {"sessions": [_SESSION], "nextPageToken": "", "totalSize": 1, "position": s.POSITION},
    "SessionReportV1": {"event": SessionReport.SETTLED, "at": s.UPDATED, "blocked": False},
    "SessionMessagesV1": {
        "messages": [{"id": "41", "text": "Your pull request merged.", "sentOn": s.UPDATED}],
    },
    "SessionHookAnswerV1": {},
    "AccountV1": _ACCOUNT,
    "AccountsV1": {"accounts": [_ACCOUNT]},
    "HarnessesV1": {"tiers": [ModelClass.STANDARD, ModelClass.DEEP], "harnesses": [_HARNESS], "etag": s.ETAG},
    "HarnessesRequestV1": {"tiers": [ModelClass.STANDARD, ModelClass.DEEP], "selected": "claude-code"},
    "SchedulerReadV1": {"position": s.POSITION, "status": _SCHEDULER},
    "BoardReadV1": {
        "taskPrefix": s.PREFIX,
        "roles": _ROLES,
        "phaseMachine": "work",
        "states": [
            {"id": Lane.READY, "label": "Ready", "ended": False},
            {"id": Lane.DONE, "label": "Done", "ended": True},
        ],
        "views": {},
    },
    "ContractReport": {"ok": True, "checks": [{"check": "database", "status": CheckStatus.PASS, "reason": ""}]},
    "ReadyReport": {"ready": True, "components": {"database": {"ready": True, "detail": "reachable"}}},
    "GitHubDelivery": {
        "action": "closed",
        "repository": {"full_name": "example/app"},
        "pull_request": {"number": 12, "merged": True, "html_url": s.PULL},
    },
}

_EVENT = {"specversion": "1.0", "time": s.ENTERED}

#: The bodies no schema name tells apart: each intake route's payload, and an answer that names what it opened.
OWN: dict[tuple[str, str], Any] = {
    ("post_ingest_job", "request"): _EVENT
    | {
        "id": "nightly-backup-4821-upload",
        "source": "ci-runner",
        "type": "StepFinished",
        "subject": "4821",
        "data": {"workflow": s.JOB, "step": "upload", "status": RunStatus.SUCCEEDED},
    },
    ("post_ingest_deploy", "request"): _EVENT
    | {
        "id": "web-4f2a9c1",
        "source": "deployer",
        "type": "APPLIED",
        "machine": "deploy",
        "actor": "deployer",
        "run": "web",
        "data": {"sha": "4f2a9c1"},
    },
    ("post_ingest_grafana", "request"): _EVENT
    | {
        "id": "orders-latency-1768498200",
        "source": "grafana",
        "type": "FIRING",
        "machine": "alert",
        "actor": "grafana",
        "run": "orders-latency",
    },
    ("post_ingest_agent", "request"): _EVENT
    | {
        "id": "build-4f2a9c1",
        "source": "ci-bot",
        "type": "BUILT",
        "machine": "delivery",
        "actor": "ci",
        "subject": s.TASK,
    },
    ("post_intake_grafana", "request"): {
        "status": "firing",
        "alerts": [
            {
                "status": "firing",
                "labels": {"alertname": "orders-latency"},
                "annotations": {"summary": "The orders list takes over two seconds."},
                "startsAt": s.ENTERED,
            }
        ],
    },
    ("post_api_v1_incidents", "202"): {"accepted": True, "id": s.TASK_ID, "key": s.TASK},
    ("post_api_v1_sessions_hook", "request"): {"hook_event_name": "Stop", "session_id": s.SESSION},
    ("post_api_v1_accounts_name_reportUsage", "request"): {
        "rate_limits": {"five_hour": {"used_percentage": 42.5, "resets_at": 1767225600}}
    },
}


def _refusal(code: int, status: str, message: str) -> dict[str, Any]:
    return {"error": {"code": code, "status": status, "message": message, "details": [{"reason": status}]}}


#: What every operation answers a refusal and a server that cannot answer with, by status group.
REFUSALS: dict[str, Any] = {
    "4XX": _refusal(404, "NOT_FOUND", "No record of that name."),
    "5XX": _refusal(503, "UNAVAILABLE", "The store did not answer in time; send the request again."),
}
