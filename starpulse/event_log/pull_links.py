"""Which `pull_requests` row each `task_links` row names: a link is written by its `ref` (`change:github:owner/name:7`),
and its `pull_request_id` is the row of that repository and number, null while the pull store holds none."""

from collections.abc import Iterable

from sqlalchemy import Connection, ScalarSelect, bindparam, select, update

from starpulse.event_log.tables import pull_requests, task_links

PREFIX = "change:github:"


def pull_id(ref: str) -> ScalarSelect | None:
    """The id of the pull request `ref` names, as a value for a link's `pull_request_id`; None for a `ref` naming none."""
    repo, _, number = ref.removeprefix(PREFIX).rpartition(":")
    if not ref.startswith(PREFIX) or not number.isdecimal():
        return None
    return (
        select(pull_requests.c.id)
        .where(pull_requests.c.repo == repo, pull_requests.c.number == int(number))
        .scalar_subquery()
    )


def attach(db: Connection, pulls: Iterable[tuple[str, int]]) -> None:
    """Point each link naming a (repository, number) of `pulls` at the row the pull store now holds for it."""
    named = [{"link": f"{PREFIX}{repo}:{number}", "repo": repo, "number": number} for repo, number in pulls]
    row = select(pull_requests.c.id).where(
        pull_requests.c.repo == bindparam("repo"), pull_requests.c.number == bindparam("number")
    )
    db.execute(
        update(task_links)
        .where(task_links.c.ref == bindparam("link"), task_links.c.pull_request_id.is_(None))
        .values(pull_request_id=row.scalar_subquery()),
        named,
    )
