"""The short notes a task keeps from the review lenses that ran on its change."""

from typing import Annotated, TypedDict

from pydantic import AfterValidator, ConfigDict, Field, StringConstraints, TypeAdapter, with_config

__all__ = ["LENS_NOTES", "LensNote", "LensNotes"]

_Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


@with_config(ConfigDict(extra="forbid"))
class LensNote(TypedDict):
    """One lens's note in one review round. StarPulse reads none of it."""

    lens: Annotated[_Text, Field(description="The name of the review lens that wrote it.")]
    round: Annotated[int, Field(ge=1, description="Which review round it ran in, from 1.")]
    note: Annotated[_Text, Field(description="What the lens said, in short.")]


def _noted_once(notes: list[LensNote]) -> list[LensNote]:
    if len({(note["lens"], note["round"]) for note in notes}) < len(notes):
        raise ValueError("a lens is noted twice in one round")
    return notes


#: A task's whole list as written.
LensNotes = Annotated[
    list[LensNote],
    AfterValidator(_noted_once),
    Field(description="The task's lens notes, replacing the list; a lens has one in a round."),
]
LENS_NOTES = TypeAdapter(LensNotes)
