"""`/api/v1/doctor`: the contract report; `/api/v1/health`: the readiness report."""

from pydantic import Field

from starpulse.contracts.api._base import _Api
from starpulse.contracts.values.store_values import CheckStatus


class ContractCheck(_Api):
    """One check of the contract between the config and the machines' DAG cues."""

    check: str = Field(description="`cue:<dag>` or `repo:<name>`.")
    status: CheckStatus
    reason: str


class ContractReport(_Api):
    """The contract checks `starpulse doctor` runs; `ok` is false when any fails."""

    ok: bool
    checks: list[ContractCheck]


class ReadyComponent(_Api):
    """One part of the server `/api/v1/health` judges."""

    ready: bool
    detail: str


class ReadyReport(_Api):
    """Whether the server can serve the board; `components` names `store`, `board`, `writer` and `contexts`, and the route
    answers 503 with this body when any is not ready. `migration` names a `starpulse migrate` holding the store's write
    lock."""

    ready: bool
    components: dict[str, ReadyComponent]
    migration: str | None = None
