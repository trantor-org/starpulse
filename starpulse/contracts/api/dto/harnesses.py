"""`/api/harnesses` and `/api/sessions`."""

from pydantic import AwareDatetime

from starpulse.contracts.api._base import _Api, _Request
from starpulse.contracts.harness import Harness


class HarnessTier(_Api):
    model: str
    efforts: list[str]
    models: dict[str, str] | None = None
    """Per-effort model ids when a harness embeds effort in the model id; omitted when every effort shares `model`."""
    run_efforts: dict[str, str] | None = None
    """The effort a session for each board effort runs at; omitted when every session runs at its board effort."""


class HarnessBody(_Api):
    name: Harness
    label: str
    sessions: bool
    reason: str | None
    tiers: dict[str, HarnessTier]


class HarnessTierRequest(HarnessTier):
    """A tier as `PUT /api/harnesses` takes it: an unknown key is refused."""

    model_config = _Request.model_config


class HarnessBodyRequest(HarnessBody):
    """A harness as `PUT /api/harnesses` takes it, whole, as GET answers it: an unknown key is refused."""

    model_config = _Request.model_config
    tiers: dict[str, HarnessTierRequest]


class Harnesses(_Api):
    """`GET /api/harnesses`: the tiers in order and each harness with its models and efforts."""

    tiers: list[str]
    harnesses: list[HarnessBody]


class SessionTask(_Api):
    """The task a session works: found by `uuid`, `key` for display."""

    uuid: str
    key: str


class HarnessSession(_Api):
    session: str
    harness: str
    task: SessionTask | None = None
    state: str
    lastTurnAt: AwareDatetime | None = None


class HarnessSessions(_Api):
    """`GET /api/sessions`: every harness's sessions and the stream position they were read at."""

    position: int
    items: list[HarnessSession]
