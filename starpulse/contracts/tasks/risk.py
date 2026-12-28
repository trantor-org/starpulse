"""A task's named risks, each open or cleared, and the one value the board works out of them."""

from collections.abc import Mapping, Sequence
from typing import Annotated, Any, Literal, NotRequired, TypedDict

from pydantic import AfterValidator, ConfigDict, Field, StringConstraints, TypeAdapter, with_config

__all__ = ["RISKS", "UNSAID", "Risk", "RiskState", "Risks", "risk_state"]

#: `UNRECORDED` while the list was never written, `NONE` for an empty one, `OPEN` while any entry is.
RiskState = Literal["UNRECORDED", "NONE", "OPEN", "CLEARED"]


@with_config(ConfigDict(extra="forbid"))
class Risk(TypedDict):
    """One risk of a task. StarPulse reads only `state`; every other item is the writer's own text."""

    name: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=1),
        Field(description="What the risk is called; a task names each once."),
    ]
    state: Annotated[Literal["OPEN", "CLEARED"], Field(description="Whether it still stands (`OPEN`) or is `CLEARED`.")]
    proof: NotRequired[Annotated[str, Field(description="What clears the risk; empty when not said.")]]
    summary: NotRequired[Annotated[str, Field(description="What could go wrong, in short; empty when not said.")]]
    task: NotRequired[Annotated[str, Field(description="The task filed for work left undone; empty for none.")]]
    words: NotRequired[Annotated[str, Field(description="What the operator said of it; empty for nothing.")]]
    citation: NotRequired[Annotated[str, Field(description="Where the operator wrote `words`; empty for none.")]]


def _named_once(risks: list[Risk]) -> list[Risk]:
    if len({risk["name"] for risk in risks}) < len(risks):
        raise ValueError("a risk is named twice")
    return risks


#: A task's whole list as written.
Risks = Annotated[
    list[Risk],
    AfterValidator(_named_once),
    Field(description="The task's risks, replacing the list; names are unique."),
]
RISKS = TypeAdapter(Risks)

#: The items a written risk leaves out, so a stored one holds every item.
UNSAID = dict.fromkeys(Risk.__optional_keys__, "")


def risk_state(risks: Sequence[Mapping[str, Any]] | None) -> RiskState:
    """The one value of `risks`, which a policy condition tests."""
    if risks is None:
        return "UNRECORDED"
    if not risks:
        return "NONE"
    return "OPEN" if any(risk["state"] == "OPEN" for risk in risks) else "CLEARED"
