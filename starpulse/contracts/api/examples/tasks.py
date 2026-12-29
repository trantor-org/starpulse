"""The examples of the Task reads and writes, by schema name."""

from typing import Any

from starpulse.contracts.api.examples import samples as s
from starpulse.contracts.values.pull_values import ChecksVerdict, Conflict, TaskLinkRole
from starpulse.contracts.values.state_values import Lane
from starpulse.contracts.values.store_values import ActionOutcome
from starpulse.contracts.values.task_values import EffortLevel, ModelClass, ProofKind, Rating, TierName

_STATE_TIME = {"seconds": 2520.0, "stays": 1}
_DEPENDENCY = {
    "kind": "TASK",
    "taskKey": s.EARLIER_TASK,
    "taskTitle": s.EARLIER_TITLE,
    "taskState": Lane.DONE,
    "done": True,
}
_PULL = {
    "repo": "example/app",
    "number": 12,
    "state": "OPEN",
    "isDraft": False,
    "checksVerdict": ChecksVerdict.PASSED,
    "checksSettled": True,
    "conflictVerdict": Conflict.MERGEABLE,
    "threads": 0,
    "url": s.PULL,
}
_CRITERION = {"text": "The list takes pageSize and pageToken", "checked": True, "n": 1, "proof": ProofKind.WORD}

_LISTED: dict[str, Any] = {
    "id": s.TASK_ID,
    "key": s.TASK,
    "title": s.TASK_TITLE,
    "state": s.WORKING,
    "previousLane": Lane.READY,
    "assignee": s.SESSION,
    "milestoneId": s.MILESTONE_ID,
    "tier": TierName.STANDARD,
    "type": "feature",
    "kind": "execute",
    "size": 3,
    "followsId": s.EARLIER_TASK_ID,
    "followsKey": s.EARLIER_TASK,
    "timeBudget": 1800,
    "source": "",
    "model": ModelClass.STANDARD,
    "effort": EffortLevel.HIGH,
    "labels": ["api"],
    "createdOn": s.CREATED,
    "enteredOn": s.ENTERED,
    "updatedOn": s.UPDATED,
    "workable": True,
    "awaiting": None,
    "blockedReason": None,
    "frozen": None,
    "startCriteria": [],
    "pauseReason": "",
    "stateTime": _STATE_TIME,
    "completedOn": None,
    "archivedOn": None,
    "rel": {"pullRequests": [_PULL]},
}
_SUMMARY = _LISTED | {"dependencies": [_DEPENDENCY], "etag": s.ETAG}
_COMMENT = {
    "n": 1,
    "at": s.UPDATED,
    "actor": "operator",
    "text": "Keep the old sort order.",
    "parkNote": False,
    "harness": "",
}
_DETAIL = _SUMMARY | {
    "impact": Rating.MEDIUM,
    "urgency": Rating.LOW,
    "causedBy": "",
    "risks": None,
    "riskState": "UNRECORDED",
    "lensNotes": [],
    "description": "## Outcome\n\nThe orders list answers one page at a time.",
    "notes": "",
    "plan": "Add the page query, then the token.",
    "finalSummary": "",
    "references": ["app/orders/api.py"],
    "documentation": [s.DOC],
    "criteria": [_CRITERION],
    "definitionOfDone": [],
    "stateTimes": {Lane.READY: {"seconds": 5160.0, "stays": 1}},
    "planRevisions": 0,
    "rel": {
        "sessions": [
            {
                "session": s.SESSION,
                "harness": "claude-code",
                "boundOn": s.ENTERED,
                "replaces": None,
                "model": "claude-sonnet-5-6",
                "effort": EffortLevel.HIGH,
                "reason": "claim",
            }
        ],
        "incident": None,
        "pullRequests": [_PULL],
    },
}
_WRITTEN = _SUMMARY | {"warnings": []}
_ARCHIVED = _SUMMARY | {
    "state": Lane.ARCHIVED,
    "previousLane": s.WORKING,
    "assignee": "",
    "enteredOn": s.UPDATED,
    "workable": False,
    "stateTime": {"seconds": 0.0, "stays": 0},
    "archivedOn": s.UPDATED,
}

_ROW = s.ROW | {"trail": [{"state": "open", "event": "PR_OPENED", "occurredOn": s.ENTERED, "by": "github"}]}
_MOVE = {
    "to": Lane.REVIEW,
    "allowed": False,
    "reason": "A required check has not passed.",
    "skill": "",
    "writers": ["task-actor"],
    "actors": [{"actor": "operator", "allowed": True, "reason": "", "skill": "", "warnings": []}],
    "warnings": [],
}

_CREATE: dict[str, Any] = {
    "title": s.TASK_TITLE,
    "description": "## Outcome\n\nThe orders list answers one page at a time.",
    "kind": "execute",
    "size": 3,
    "milestone": s.MILESTONE,
    "labels": ["api"],
    "dependencies": [s.EARLIER_TASK],
    "acceptanceCriteria": ["The list takes pageSize and pageToken"],
    "actor": "operator",
}
_PATCH: dict[str, Any] = {
    "actor": "operator",
    "etag": s.ETAG,
    "changes": {"size": 5, "labels": ["api", "paging"]},
    "comment": "Sized up: the token needs a migration.",
}

OWN: dict[tuple[str, str], Any] = {("delete_api_v1_tasks_id", "200"): _ARCHIVED}

_SPEND_RECORD = {
    "taskId": s.TASK_ID,
    "key": s.TASK,
    "title": s.TASK_TITLE,
    "kind": "execute",
    "size": 3,
    "profile": "sonnet-5-6-high",
    "completedOn": s.UPDATED,
    "sessions": 1,
    "steps": 42,
    "wte": 184000,
    "normWte": 190000,
    "normRatio": 0.97,
    "stepsRatio": 1.05,
    "wtePerStepRatio": 0.92,
}
_SPEND_PHASE = {
    "phase": "implement",
    "steps": 42,
    "input": 18400,
    "output": 9100,
    "cacheRead": 640000,
    "cacheWrite": 52000,
    "wte": 184000,
    "compactions": 0,
    "models": ["claude-sonnet-5-6"],
    "backgroundModels": [],
    "overcounted": False,
    "phaseNormWte": 160000,
    "normProfile": "claude-sonnet-5-6-high",
    "noNormReason": None,
    "phaseAboveNorm": False,
}

VIEWS: dict[str, dict[str, Any]] = {
    "TaskDetailV1": {"BASIC": _SUMMARY, "FULL": _DETAIL},
    "TasksV1": {
        view: {"tasks": [task], "nextPageToken": "", "totalSize": 1, "position": s.POSITION}
        for view, task in (("BASIC", _LISTED), ("FULL", _DETAIL | {"comments": [_COMMENT]}))
    },
    "TaskSpendRecordListV1": {
        view: {"spend": [record], "nextPageToken": "", "totalSize": 1}
        for view, record in (("BASIC", _SPEND_RECORD), ("FULL", _SPEND_RECORD | {"phases": [_SPEND_PHASE]}))
    },
}

BODIES: dict[str, Any] = {
    "TaskSummaryV1": _SUMMARY,
    "TaskWrittenV1": _WRITTEN,
    "TasksWrittenV1": {"tasks": [_WRITTEN]},
    "CreateRequestV1": _CREATE,
    "BatchCreateRequestV1": {"requests": [_CREATE]},
    "BatchUpdateRequestV1": {"requests": [_PATCH | {"task": s.TASK}]},
    "TaskPatchRequestV1": _PATCH,
    "TaskJudgeRequestV1": {
        "actor": "operator",
        "task": {"id": s.TASK, "status": Lane.READY},
        "changes": {"size": 5},
    },
    "TaskVerdictV1": {"allowed": True, "reason": "", "rule": "", "skill": "", "warnings": []},
    "TaskStartRequest": {
        "model": ModelClass.STANDARD,
        "effort": EffortLevel.HIGH,
        "harness": "claude-code",
        "actor": "operator",
    },
    "TaskRestartRequest": {"requestId": "3b9f6a0e-58c4-4f1b-a2d7-9e1c0b7a6f42"},
    "TaskFinishPhaseRequest": {"phase": "build", "outcome": "passed"},
    "TaskSwitchRequestV1": {"account": "spare"},
    "TaskTakeRequestV1": {"session": s.SESSION, "harness": "claude-code"},
    "TaskLinkRequestV1": {"url": s.PULL, "role": TaskLinkRole.DELIVERS, "session": s.SESSION, "harness": "claude-code"},
    "TaskLinkAnswerV1": {"written": True},
    "IncidentRequest": {
        "actor": "operator",
        "type": "alert",
        "key": "orders-latency",
        "failure": "The orders list takes over two seconds.",
    },
    "CommentsV1": {"comments": [_COMMENT], "nextPageToken": "", "totalSize": 1},
    "TaskMoves": {"items": [_MOVE]},
    "MachineTaskPageV1": {"position": s.POSITION, "rows": [_ROW], "nextPageToken": "", "totalSize": 1},
    "TaskRelationsV1": {
        "taskRelations": [
            {
                "type": "WAITS_ON",
                "taskId": s.TASK_ID,
                "taskKey": s.TASK,
                "relatedTaskId": s.EARLIER_TASK_ID,
                "relatedTaskKey": s.EARLIER_TASK,
                "criterion": None,
                "source": None,
                "done": False,
            }
        ],
        "nextPageToken": "",
        "totalSize": 1,
        "position": s.POSITION,
    },
    "WorkspaceV1": {
        "kind": "harness",
        "folder": "/srv/app/worktrees/proj-45",
        "madeOn": s.ENTERED,
        "readyOn": s.ENTERED,
        "removedOn": None,
    },
    "TaskRecordV1": {
        "task": _DETAIL,
        "rows": [_ROW],
        "moves": [_MOVE],
        "milestone": {"title": s.MILESTONE_TITLE, "description": "Every orders read is paged.", "specs": [s.DOC]},
        "docs": [{"key": s.DOC, "title": s.DOC_TITLE, "type": "specification"}],
        "faults": [],
    },
    "TaskSpendV1": _SPEND_RECORD
    | {
        "phases": [_SPEND_PHASE],
        "items": [
            {
                "task": s.TASK,
                "phase": "implement",
                "sessions": 1,
                "kind": "execute",
                "size": 3,
                "steps": 42,
                "input": 18400,
                "output": 9100,
                "cacheRead": 640000,
                "cacheWrite": 52000,
                "wte": 184000,
                "compactions": 0,
                "models": ["claude-sonnet-5-6"],
                "backgroundModels": [],
                "taskWte": 212000,
                "overcounted": False,
                "normWte": 190000,
                "aboveNorm": False,
                "phaseNormWte": 160000,
                "normProfile": "standard/high",
                "noNormReason": None,
                "phaseAboveNorm": False,
            }
        ],
    },
    "TaskSpendListV1": {
        "items": [
            {
                "taskId": s.TASK_ID,
                "key": s.TASK,
                "title": s.TASK_TITLE,
                "kind": "execute",
                "size": 3,
                "profile": "standard/high",
                "completedOn": s.UPDATED,
                "steps": 58,
                "wte": 212000,
                "normWte": 190000,
                "normRatio": 1.12,
                "stepsRatio": 1.05,
                "wtePerStepRatio": 1.07,
            }
        ],
        "nextPageToken": "",
        "totalSize": 1,
    },
    "ActorHistoryV1": {
        "history": [
            {
                "id": "8412",
                "taskId": s.TASK_ID,
                "action": "send_message",
                "policy": s.POLICY,
                "policyVersion": 3,
                "rule": "tell-the-holder",
                "outcome": ActionOutcome.DONE,
                "reason": None,
                "startedOn": s.ENTERED,
                "endedOn": s.ENTERED,
            }
        ],
        "nextPageToken": "",
        "totalSize": 1,
    },
    "ActionRunListV1": {
        "items": [
            {
                "id": "8412",
                "taskId": s.TASK_ID,
                "kind": "send_message",
                "policy": s.POLICY,
                "policyVersion": 3,
                "rule": "tell-the-holder",
                "outcome": ActionOutcome.DONE,
                "reason": None,
                "startedOn": s.ENTERED,
                "endedOn": s.ENTERED,
            }
        ],
        "nextPageToken": "",
        "totalSize": 1,
    },
    "AlertOwnerTaskListV1": {
        "items": [
            {
                "alert": "orders-latency",
                "taskId": s.TASK_ID,
                "key": s.TASK,
                "title": s.TASK_TITLE,
                "state": s.WORKING,
                "createdOn": s.CREATED,
            }
        ],
        "nextPageToken": "",
        "totalSize": 1,
    },
}
