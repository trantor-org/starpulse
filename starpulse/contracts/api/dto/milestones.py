"""The milestones, docs and retired records."""

from typing import Any

from pydantic import Field

from starpulse.contracts.api._base import _Api


class TaskRecord(_Api):
    """The full record of a task from the board's reader, keyed by its editable fields: a `task-records` row, and the
    task query's `record`."""

    id: str = Field("", description="The task's stored UUID, which never changes with its key; empty for a task with none yet.")
    key: str = Field("", description="The task's key, such as `TASK-45`: the same as `task`.")
    aliases: list[str] = Field(default_factory=list, description="The keys the task answered to before a rename: each still resolves.")
    task: str
    record: dict[str, Any]
    archived: bool = Field(False, description="The task was archived: read from the archive, off the board's lanes.")
    entered: float | None = Field(None, description="When the task last changed in the read model: its entry into its lane, an archived Done task's into Done.")
    done: str | None = Field(None, description="The id of the board's Done lane, which a task's status is read against.")


class TaskRecords(_Api):
    """`GET /api/task-records?ids=A,B`: the `TaskRecord` of each named task the board can read, in the order named."""

    records: list[TaskRecord]


class MilestoneRecord(_Api):
    """A milestone as the board's reader gives it: its sections as text and bullet lists, and its whole description."""

    id: str = Field(description="The UUID, which never changes with its key; the key itself until one is stamped.")
    key: str = Field(description="The key it is filed under, such as `m-12`: what a rename changes and an alias remembers.")
    aliases: list[str] = Field(default_factory=list, description="The keys it answered to before a rename: each still resolves.")
    title: str
    outcome: str
    specs: list[str]
    adrs: list[str]
    retro: str
    description: str
    archived: bool = Field(False, description="The milestone was archived: read from the archive, off the open ones.")
    revision: str = Field(description="What a `PUT /api/milestones/{id}` names as its `base` to write only over this record.")


class Milestones(_Api):
    """`POST /api/milestones`: one page of the open milestones, by ascending number, and how many are open."""

    items: list[MilestoneRecord]
    total: int


class MilestoneShown(_Api):
    """`GET /api/milestones/<id>`: one milestone, archived or open."""

    milestone: MilestoneRecord


class DocSummary(_Api):
    """A doc as the board's lister gives it: its front matter and where it is filed, without its body."""

    id: str = Field(description="The UUID, which never changes with its key; the key itself until one is stamped.")
    key: str = Field(description="The key it is filed under, such as `doc-45`: what a rename changes and an alias remembers.")
    aliases: list[str] = Field(default_factory=list, description="The keys it answered to before a rename: each still resolves.")
    title: str
    type: str
    created_date: str
    updated_date: str
    path: str
    archived: bool = Field(False, description="The doc was archived: read from the archive, off the open ones.")


class DocRecord(DocSummary):
    """A doc as the board's reader gives it: the summary and the text after its front matter."""

    body: str
    revision: str = Field(description="What a `PUT /api/docs/{id}` names as its `base` to write only over this record.")


class Docs(_Api):
    """`POST /api/docs`: one page of the named docs the board keeps, without bodies, in the order asked, and how many
    of the named ids it holds."""

    items: list[DocSummary]
    total: int


class DocShown(_Api):
    """`GET /api/docs/<id>`: one doc, archived or open."""

    doc: DocRecord


class RetiredTask(_Api):
    """A retired task as the board's history store keeps it: its id, its file name and the file's text, byte-for-byte."""

    task: str
    name: str
    text: str
    legacy: str = Field(description="Why the record is legacy: a retired task is kept as file text, never as Events.")


class RetiredDependencies(_Api):
    """A retired task's id and the task ids its file lists as dependencies, with no name or text."""

    task: str
    dependencies: list[str]


class RetiredTasks(_Api):
    """`GET /api/retired[?task=<id>][&milestone=<id>][&fields=dependencies][&limit=<n>][&before=<cursor>]`: the one
    retired task `task` names, those of `milestone`, or else a page of them, newest retired first, with `next` the
    `before` of the page that follows (null on the last); with `fields=dependencies` each is `{task, dependencies}`
    alone."""

    tasks: list[RetiredTask] | list[RetiredDependencies]
    next: str | None = Field(None, description="The `before` cursor of the next page; null on the last page.")
