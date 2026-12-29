"""The examples of the records (docs, milestones, machines, policies and the owner's lists), by schema name."""

from typing import Any

from starpulse.contracts.api.examples import samples as s

_DOC: dict[str, Any] = {
    "id": s.DOC_ID,
    "key": s.DOC,
    "aliases": [],
    "title": s.DOC_TITLE,
    "type": "specification",
    "createdOn": s.CREATED,
    "updatedOn": s.UPDATED,
    "path": "specifications/orders-list-paging.md",
    "milestoneId": s.MILESTONE_ID,
    "etag": s.ETAG,
    "createdBy": "operator",
    "updatedBy": "operator",
}
_DOC_RECORD = _DOC | {"body": "# Orders list paging\n\nThe list answers at most 50 orders a page."}

_MILESTONE: dict[str, Any] = {
    "id": s.MILESTONE_ID,
    "key": s.MILESTONE,
    "aliases": [],
    "title": s.MILESTONE_TITLE,
    "outcome": "Every orders read is paged.",
    "specs": [s.DOC],
    "adrs": [],
    "retro": "",
    "description": "",
    "done": 1,
    "total": 2,
    "etag": s.ETAG,
    "createdOn": s.CREATED,
    "updatedOn": s.UPDATED,
    "createdBy": "operator",
    "updatedBy": "operator",
}

_MACHINE_ROW = {"name": s.MACHINE, "type": "machine", "parents": [], "etag": s.ETAG}

_BINDING = {
    "name": "tell-the-holder",
    "hook": {"point": "transition", "machine": s.MACHINE, "event": "PR_MERGED"},
    "action": {"kind": "send_message", "text": "Your pull request merged."},
}
_POLICY: dict[str, Any] = {
    "id": "01999a3e-6f10-7b82-9d4c-71e5a0c8b3f6",
    "name": s.POLICY,
    "on": True,
    "bindings": [_BINDING],
    "version": "3",
    "etag": s.ETAG,
}

_KIND = {"key": "execute", "label": "Execute", "path": ["build", "qa", "review"]}

VIEWS: dict[str, dict[str, Any]] = {
    "DocRecordV1": {"BASIC": _DOC, "FULL": _DOC_RECORD},
    "DocsV1": {
        view: {"docs": [doc], "nextPageToken": "", "totalSize": 1}
        for view, doc in (("BASIC", _DOC), ("FULL", _DOC_RECORD))
    },
    "MachineRecord": {"BASIC": _MACHINE_ROW, "FULL": s.MACHINE_RECORD},
    "MachinesV1": {
        view: {"machines": [machine], "nextPageToken": "", "totalSize": 1}
        for view, machine in (("BASIC", _MACHINE_ROW), ("FULL", s.MACHINE_RECORD))
    },
}

BODIES: dict[str, Any] = {
    "DocSummaryV1": _DOC,
    "DocCreateRequestV1": {
        "title": s.DOC_TITLE,
        "type": "specification",
        "milestone": s.MILESTONE,
        "body": _DOC_RECORD["body"],
    },
    "DocPatchRequestV1": {"etag": s.ETAG, "fields": {"title": s.DOC_TITLE}},
    "MilestoneV1": _MILESTONE,
    "MilestonesV1": {"milestones": [_MILESTONE], "nextPageToken": "", "totalSize": 1},
    "MilestoneCreateRequestV1": {"title": s.MILESTONE_TITLE, "outcome": "Every orders read is paged."},
    "MilestonePatchRequestV1": {"etag": s.ETAG, "fields": {"retro": "Paging cut the list's p95 to 80 ms."}},
    "MachineRecord": s.MACHINE_RECORD,
    "MachineRow": _MACHINE_ROW,
    "MachineDrawing": {"steps": [{"states": [{"id": "open", "x": 120, "y": 80, "r": 24}], "paths": []}]},
    "MachinePatchV1": {
        "etag": s.ETAG,
        "states": s.MACHINE_RECORD["states"],
        "transitions": s.MACHINE_RECORD["transitions"],
    },
    "MachineHistoryV1": {"position": s.POSITION, "history": [s.ENTRY], "nextPageToken": "", "totalSize": 1},
    "MachineStateCountsV1": {
        "position": s.POSITION,
        "counts": [{"machine": s.MACHINE, "state": "open", "count": 4, "runs": 0}],
        "nextPageToken": "",
        "totalSize": 1,
    },
    "MachineRowsV1": {"position": s.POSITION, "rows": [s.ROW], "nextPageToken": "", "totalSize": 1},
    "MachineRowCountsV1": {
        "position": s.POSITION,
        "counts": [{"machine": s.MACHINE, "state": "open", "count": 4, "runs": 0}],
        "nextPageToken": "",
        "totalSize": 1,
    },
    "TransitionRequestV1": {"key": s.ROW["key"], "event": "PR_MERGED"},
    "TransitionV1": {
        "machine": s.MACHINE,
        "key": s.ROW["key"],
        "taskId": None,
        "from": "open",
        "to": "merged",
        "event": "PR_MERGED",
        "by": "operator",
        "occurredOn": s.UPDATED,
        "latest": True,
        "final": True,
        "warnings": [],
    },
    "AllowedTransitionsV1": {
        "transitions": [
            {
                "event": "PR_MERGED",
                "to": "merged",
                "allowed": True,
                "sendable": True,
                "writers": [],
                "reason": "",
                "skill": "",
                "warnings": [],
            }
        ],
        "nextPageToken": "",
        "totalSize": 1,
    },
    "PolicyV1": _POLICY,
    "PoliciesV1": {"policies": [_POLICY], "nextPageToken": "", "totalSize": 1},
    "PolicyCreateV1": {"name": s.POLICY, "on": True, "bindings": [_BINDING]},
    "PolicyPatchV1": {"etag": s.ETAG, "on": False},
    "RoleListV1": {"roles": [{"key": "operator", "label": "Operator", "retired": False}], "version": 4},
    "RoleListWriteV1": {"roles": [{"key": "operator", "label": "Operator"}]},
    "TaskKindListV1": {"taskKinds": [_KIND | {"retired": False, "timeBudgets": {"3": 1800}}], "version": 4},
    "TaskKindListWriteV1": {"taskKinds": [_KIND]},
    "TaskTypeListV1": {"taskTypes": [{"key": "feature", "label": "Feature", "retired": False}], "version": 4},
    "TaskTypeListWriteV1": {"taskTypes": [{"key": "feature", "label": "Feature"}]},
}

_REASON = {"archiveReason": s.ARCHIVE_REASON}
_ARCHIVED = _REASON | {"archivedOn": s.UPDATED}

#: An archive call answers the record archived.
OWN: dict[tuple[str, str], Any] = {
    ("delete_api_v1_docs_id", "200"): _DOC | _ARCHIVED,
    ("delete_api_v1_milestones_id", "200"): _MILESTONE | _ARCHIVED,
    ("delete_api_v1_machines_name", "200"): _MACHINE_ROW | _REASON,
    ("delete_api_v1_policies_name", "200"): _POLICY | _REASON,
}
