"""The base models of the API: a body the server sends, and a body the server takes."""

from typing import Annotated

from pydantic import ConfigDict, Field

from starpulse.contracts.requests.refusals import Sent as _Api

#: The most characters a `requestId` holds, in a body or a query.
REQUEST_ID_MAX = 128
REQUEST_ID_MEANING = "The client's key for this send: a write sent again with it answers the first send's answer."
#: A `requestId` in a body that is a request of its own: the client's key for one send of a write, in no dump.
RequestId = Annotated[
    str | None,
    Field(exclude=True, min_length=1, max_length=REQUEST_ID_MAX, description=REQUEST_ID_MEANING),
]


class _Request(_Api):
    """A body the server takes: unknown fields are an error, so a misspelt field is refused instead of dropped."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)
