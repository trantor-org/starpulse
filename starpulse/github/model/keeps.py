"""The GitHub adapter's declaration: each event type it accepts and the payload paths it keeps, each with the reader that
needs it. A delivery is cut to these paths before it reaches the intake stream, so a reader that wants another path adds it here."""

from starpulse.intake.declaration import Kept

__all__ = ["KEEPS"]


def _read(reader: str, *paths: str) -> Kept:
    return dict.fromkeys(paths, reader)


_REPOSITORY = _read(
    "every consumer and the relay: the repository the delivery is about", "repository.full_name", "action"
)
_PULL = _read(
    "the pull request record (`pull.deliveries`), the machine facts (`events.facts_of`), the relay's head and base checks",
    "pull_request.number",
    "pull_request.state",
    "pull_request.draft",
    "pull_request.merged",
    "pull_request.merged_at",
    "pull_request.merged_by.type",
    "pull_request.merge_commit_sha",
    "pull_request.closed_at",
    "pull_request.created_at",
    "pull_request.updated_at",
    "pull_request.title",
    "pull_request.body",
    "pull_request.base.ref",
    "pull_request.base.sha",
    "pull_request.head.ref",
    "pull_request.head.sha",
    "pull_request.head.repo.full_name",
    "pull_request.user.type",
)
_SUITE = (
    "id",
    "status",
    "conclusion",
    "head_sha",
    "head_branch",
    "created_at",
    "updated_at",
    "completed_at",
    "started_at",
)


def _checks(key: str) -> Kept:
    return _read(
        "the check facts (`checks.report_of`, `pull.facts`) and the relay's red-main and renovate checks",
        *(f"{key}.{name}" for name in _SUITE),
        f"{key}.name",
        f"{key}.app.slug",
        f"{key}.pull_requests.number",
        f"{key}.pull_requests.base.sha",
        f"{key}.check_suite.id",
        f"{key}.check_suite.head_branch",
        f"{key}.output.summary",
        f"{key}.details_url",
        f"{key}.html_url",
    )


KEEPS: dict[str, Kept] = {
    "pull_request": {
        **_REPOSITORY,
        "number": "the relay's pull request number",
        "label.name": "the label a `labeled` or `unlabeled` delivery adds or removes, mirrored onto the linked tasks",
        "changes.body": "the pull request's body edit fact: only that `body` is named in `changes` is read",
        "changes.base.ref.from": "a retarget, whose files are listed again: only that `base` is named in `changes` is read",
        **_PULL,
    },
    "pull_request_review": {**_REPOSITORY, "review.id": "the relay's settle subject"},
    "pull_request_review_comment": {
        **_REPOSITORY,
        "pull_request.number": "the thread record's pull request",
        "comment.id": "the thread's key and the relay's settle subject",
        "comment.user.login": "the thread's author",
        "comment.in_reply_to_id": "a reply joins a thread an earlier comment opened",
    },
    "pull_request_review_thread": {
        **_REPOSITORY,
        "pull_request.number": "the thread record's pull request",
        "thread.comments.id": "the thread's key",
        "thread.comments.user.login": "the thread's author",
    },
    "push": {
        **_REPOSITORY,
        **_read(
            "the force-push and merge readers (`pull.deliveries`, `pull.reads`) and the relay's main push",
            "ref",
            "before",
            "after",
            "deleted",
            "forced",
            "commits.id",
            "commits.message",
            "commits.committer.username",
            "repository.default_branch",
            "repository.pushed_at",
        ),
    },
    "check_run": {**_REPOSITORY, **_checks("check_run")},
    "check_suite": {**_REPOSITORY, **_checks("check_suite"), "repository.default_branch": "the main-checked test"},
    "workflow_run": {
        **_REPOSITORY,
        **_read(
            "the run projection (`events.run_event_of`) and the suite record (`pull.facts`)",
            "workflow_run.id",
            "workflow_run.path",
            "workflow_run.head_sha",
            "workflow_run.head_branch",
            "workflow_run.check_suite_id",
            "workflow_run.run_attempt",
            "workflow_run.status",
            "workflow_run.conclusion",
            "workflow_run.created_at",
            "workflow_run.updated_at",
            "repository.default_branch",
        ),
    },
    "status": {
        **_REPOSITORY,
        **_read(
            "the status check fact and the relay's seed-ended and release status",
            "sha",
            "context",
            "state",
            "id",
            "updated_at",
            "target_url",
            "description",
        ),
    },
    "merge_group": {**_REPOSITORY, "merge_group.head_sha": "the relay's settle subject"},
    "workflow_job": {**_REPOSITORY, "workflow_job.id": "the relay's settle subject"},
    "deployment_status": {
        **_REPOSITORY,
        **_read(
            "the relay's deploy-succeeded job",
            "deployment_status.state",
            "deployment.environment",
            "deployment.sha",
        ),
    },
    "repository_ruleset": _REPOSITORY,
    "repository_dispatch": _REPOSITORY,
    "create": _REPOSITORY,
    "delete": _REPOSITORY,
    "merge_queue_entry": _REPOSITORY,
    "release": _REPOSITORY,
    "deploy_key": _REPOSITORY,
    "deployment": _REPOSITORY,
    "deployment_review": _REPOSITORY,
}
