"""The milestones and docs."""

from pydantic import Field

from starpulse.contracts.api._base import _Api


class MilestoneRecord(_Api):
    """A milestone as the board's reader gives it: its sections as text and bullet lists, and its whole description."""

    id: str = Field(description="The UUID, which never changes with its key; the key itself until one is stamped.")
    key: str = Field(
        description="The key it is filed under, such as `m-12`: what a rename changes and an alias remembers."
    )
    aliases: list[str] = Field(
        default_factory=list, description="The keys it answered to before a rename: each still resolves."
    )
    title: str
    outcome: str
    specs: list[str]
    adrs: list[str]
    retro: str
    description: str
    archived: bool = Field(False, description="The milestone was archived: read from the archive, off the open ones.")
    done: int = Field(0, json_schema_extra={"readOnly": True}, description="D2: Tasks of this milestone that are done.")
    total: int = Field(
        0, json_schema_extra={"readOnly": True}, description="D2: Tasks of this milestone, open and done."
    )


class Milestones(_Api):
    """`GET /api/milestones`: one page of the milestones the query keeps (the open ones by ascending number) and how many it keeps."""

    items: list[MilestoneRecord]
    total: int


class DocSummary(_Api):
    """A doc as the board's lister gives it: its front matter and where it is filed, without its body."""

    id: str = Field(description="The UUID, which never changes with its key; the key itself until one is stamped.")
    key: str = Field(
        description="The key it is filed under, such as `doc-45`: what a rename changes and an alias remembers."
    )
    aliases: list[str] = Field(
        default_factory=list, description="The keys it answered to before a rename: each still resolves."
    )
    title: str
    type: str
    created_date: str
    updated_date: str
    path: str
    archived: bool = Field(False, description="The doc was archived: read from the archive, off the open ones.")
    task: str | None = Field(None, description="The key of the task that owns the doc, null for a milestone's doc.")
    milestone: str | None = Field(
        None, description="The key of the milestone that owns the doc, null for a task's doc."
    )


class DocRecord(DocSummary):
    """A doc as the board's reader gives it: the summary and the text after its front matter."""

    body: str


class Docs(_Api):
    """`GET /api/docs`: one page of the docs the query keeps, without bodies, and how many it keeps."""

    items: list[DocSummary]
    total: int
