"""The one Milestone model: every field a request, an Event, a stored row or a response carries about a milestone, typed once.

A surface (the create body, the edit body, the milestone response, the `starpulse_milestones` columns) names a milestone
field as the model does; `EXTRA` names what a surface holds that is not milestone data, and
`tests/unit/contracts/test_task_model.py` fails on a name or a type the model does not define.
"""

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


#: Per surface, each name it gives a field other than its canonical one: a response serves the UUID as `id`, the key as `key`.
ALIASES: dict[str, dict[str, str]] = {"response": {"id": "uuid", "key": "id"}}

#: Per surface, the fields it holds that are not milestone data: a write's base, a response's revision and the keys a file's
#: rename left (a row is never renamed), a row's last write.
EXTRA: dict[str, frozenset[str]] = {
    "edit": frozenset({"base"}),
    "response": frozenset({"revision", "aliases"}),
    "column": frozenset({"at", "event_id"}),
}

#: Per surface, the fields it takes in another form than the record holds them in: none yet.
FORMS: dict[str, frozenset[str]] = {}
