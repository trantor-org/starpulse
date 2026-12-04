"""The output keys each agent verb documents in `starpulse help --agent`, and the snapshot keys a server must answer."""

SNAPSHOT_KEYS = (
    "flows",
    "dags",
    "pulls",
    "settled",
    "interactive",
    "roles",
    "error",
    "cues",
    "domains",
    "now",
)

TASK_KEYS = (
    "id",
    "key",
    "title",
    "lane",
    "phase",
    "substate",
    "unlinked",
    "skill",
    "interactive",
    "done_at",
    "created_at",
    "created_by",
    "profile",
    "assignee",
    "milestone",
    "type",
    "impact",
    "urgency",
    "labels",
    "kind",
    "size",
    "mode",
    "dependencies",
    "waiting_on",
    "criteria",
    "start_criteria",
    "ask",
    "pause_reason",
    "readable",
    "source",
    "follows",
    "prs",
    "moves",
    "released",
    "frozen",
    "holds",
    "resume_held",
    "reply_owed",
    "updated_at",
    "members",
    "documentation",
    "references",
    "description",
)


MOVE_KEYS = ("ok", "task", "to", "reason", "skill", "advice")


START_KEYS = ("ok", "task", "url", "reason", "skill")
DISPATCH_KEYS = ("ok", "task", "session", "reason", "skill", "not_live")


LIFECYCLE_KEYS = ("ok", "task", "to", "reason", "skill")


MILESTONE_KEYS = ("id", "key", "aliases", "title", "outcome", "specs", "adrs", "retro", "description", "archived", "revision")


PULL_KEYS = (
    "repo",
    "number",
    "state",
    "isDraft",
    "mergeable",
    "baseRefName",
    "headRefOid",
    "body",
    "checks",
    "requiredChecks",
    "threads",
    "unresolvedThreads",
    "headRefName",
    "updatedAt",
    "mergedAt",
    "mergeSha",
    "fetchedAt",
    "files",
)


DOC_KEYS = ("id", "key", "aliases", "title", "type", "created_date", "updated_date", "path", "body", "archived", "revision")
