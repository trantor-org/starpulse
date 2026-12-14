"""The base models of the API: a body the server sends, and a body the server takes."""

from pydantic import ConfigDict

from starpulse.contracts.refusals import Sent as _Api


class _Request(_Api):
    """A body the server takes: unknown fields are an error, so a misspelt field is refused instead of dropped."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)
