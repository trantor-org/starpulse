"""The milestones and docs."""


from pydantic import Field

from starpulse.contracts.api._base import _Api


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
