"""The base of a record StarPulse reads, and how much of a reason it keeps."""

from pydantic import BaseModel, ConfigDict

__all__ = ["REASON_CAP", "Contract"]

#: How much of a reason is kept: why an event happened or why an action failed.
REASON_CAP = 2000


class Contract(BaseModel):
    """A record StarPulse reads: unknown fields are an error, so a misspelt one is not silently lost."""

    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)
