"""The one board every example reads and writes: a task of it, the task it follows, its milestone and its doc."""

from starpulse.contracts.values.state_values import Lane

PREFIX = "PROJ"
TASK = "PROJ-45"
TASK_ID = "0199a1c2-7d3e-7b4a-9c1f-2a6b5d8e4f10"
TASK_TITLE = "Page the orders list"
#: The parts of `TASK`, which a reply sends beside it.
KEY_PARTS = {"keyLabel": PREFIX, "keyZeros": "", "keyNumber": 45, "keySuffix": ""}
EARLIER_TASK = "PROJ-44"
EARLIER_TASK_ID = "01999f08-1b6c-7a2d-8e43-5c9d0f7a2b61"
#: The UUID StarPulse gives the row of `SESSION`.
SESSION_ROW = "0199a1c3-1f4a-7c2d-8b5e-6a9d0e3f7b21"
#: The UUID of an example row that no other constant names.
ROW_ID = "01999f08-1b6c-7a2d-8e43-5c9d0f7a2b63"
EARLIER_TITLE = "Index orders by creation time"
MILESTONE = "m-3"
MILESTONE_ID = "01999c51-4a20-7f19-b6d8-0e3c7a9b1d25"
MILESTONE_TITLE = "Orders API"
DOC = "doc-7"
DOC_ID = "01999d77-9c04-7e63-a15b-48f2c6d0e839"
DOC_TITLE = "Orders list paging"

SESSION = "6f1c2b9e-4a57-4d0e-9b3a-1c8e7f5a2d64"
MACHINE = "pull-request"
POLICY = "review-handoff"
JOB = "nightly-backup"
PULL = "https://github.com/example/app/pull/12"
POSITION = 128
WORKING = Lane.IN_PROGRESS  # lane-rule: the sample board's state id, which no code reads

CREATED = "2026-01-15T16:04:00Z"
ENTERED = "2026-01-15T17:30:00Z"
UPDATED = "2026-01-15T18:12:00Z"
ETAG = "c6cbc5b40224adcd"
ARCHIVE_REASON = "Replaced by a newer record"

MACHINE_RECORD = {
    "id": ROW_ID,
    "name": MACHINE,
    "type": "machine",
    "states": [{"id": "start", "initial": True}, {"id": "open"}, {"id": "merged", "final": True}],
    "transitions": [
        {"event": "PR_OPENED", "from": "start", "to": "open"},
        {"event": "PR_MERGED", "from": "open", "to": "merged"},
    ],
    "parents": [],
    "children": [],
}
#: The task's pull request opening, as an entry of that machine's history.
ENTRY = {
    "id": ROW_ID,
    "machine": MACHINE,
    "key": TASK,
    **KEY_PARTS,
    "taskId": TASK_ID,
    "from": "start",
    "to": "open",
    "event": "PR_OPENED",
    "by": "github",
    "occurredOn": UPDATED,
    "latest": True,
    "final": False,
}
#: The task's pull request as a row of that machine.
ROW = {
    "id": ROW_ID,
    "machine": MACHINE,
    "key": "example/app#12",
    **KEY_PARTS,
    "taskId": TASK_ID,
    "state": "open",
    "steps": 2,
    "activeOn": UPDATED,
}
