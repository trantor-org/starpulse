"""The one Milestone model: every field a request, an Event, a stored row or a response carries about a milestone, typed once.

A surface (the create body, the edit body, the milestone response, the `milestones` columns) names a milestone
field as the model does; `EXTRA` names what a surface holds that is not milestone data, and
`tests/unit/contracts/test_task_model.py` fails on a name or a type the model does not define.
"""

from datetime import datetime

from pydantic import BaseModel, ConfigDict

__all__ = ["ALIASES", "EXTRA", "FORMS", "Milestone"]


class Milestone(BaseModel):
    """A milestone, as the board stores it: the outcome it ends at, its prose, its retro, and the specs and ADRs it cites."""

    model_config = ConfigDict(extra="forbid")

    id: str
    uuid: str = ""
    title: str
    outcome: str = ""
    description: str = ""
    retro: str = ""
    specs: list[str] = []
    adrs: list[str] = []
    archived: bool = False
    created_on: datetime | None = None
    archived_on: datetime | None = None
    archive_reason: str | None = None
    closed_on: datetime | None = None
    created_by: str = ""
    updated_by: str = ""


#: Per surface, each name it gives a field other than its canonical one: a response serves the UUID as `id`, the key as `key`.
ALIASES: dict[str, dict[str, str]] = {"response": {"id": "uuid", "key": "id"}, "column": {"id": "uuid", "key": "id"}}

#: Per surface, the fields it holds that are not milestone data: a response's keys a file's rename left (a row is never
#: renamed) and its task counts, a row's last write.
EXTRA: dict[str, frozenset[str]] = {
    "response": frozenset({"aliases", "done", "total"}),
    "column": frozenset({"at", "version"}),
}

#: Per surface, the fields it takes in another form than the record holds them in: none yet.
FORMS: dict[str, frozenset[str]] = {}
