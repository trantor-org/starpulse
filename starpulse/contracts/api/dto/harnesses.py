"""`/api/v1/harnesses` and `/api/v1/sessions`."""

from pydantic import AwareDatetime, Field

from starpulse.contracts.api._base import _Api, _Request
from starpulse.contracts.sessions.harness import Harness


class HarnessTier(_Api):
    model: str = Field(description="The id of the model the tier runs, as the harness names it.")
    efforts: list[str] = Field(description="The efforts the tier offers.")
    models: dict[str, str] | None = Field(
        None,
        description="Per-effort model ids when a harness embeds effort in the model id; omitted when every effort "
        "shares `model`.",
    )
    run_efforts: dict[str, str] | None = Field(
        None,
        description="The effort a session for each board effort runs at; omitted when every session runs at its board "
        "effort.",
    )


class HarnessBody(_Api):
    name: Harness = Field(description="The harness's name, as other records hold it.")
    label: str = Field(description="The name a person reads.")
    sessions: bool = Field(description="Whether StarPulse can start a session on it.")
    reason: str | None = Field(description="Why it cannot start one; null when it can.")
    tiers: dict[str, HarnessTier] = Field(description="What each tier runs on this harness, by the tier's name.")


class HarnessTierRequest(HarnessTier):
    """A tier as `PATCH /api/v1/harnesses` takes it: an unknown key is refused."""

    model_config = _Request.model_config


class HarnessBodyRequest(HarnessBody):
    """A harness as `PATCH /api/v1/harnesses` takes it, whole, as GET answers it: an unknown key is refused."""

    model_config = _Request.model_config
    tiers: dict[str, HarnessTierRequest]


class Harnesses(_Api):
    """`GET /api/v1/harnesses`: the tiers in order and each harness with its models and efforts."""

    tiers: list[str] = Field(description="The names of the tiers, such as `standard` and `deep`, in order.")
    harnesses: list[HarnessBody] = Field(description="Every harness the server knows.")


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
