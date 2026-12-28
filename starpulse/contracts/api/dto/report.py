"""`/api/v1/doctor`: the contract report; `/api/v1/health`: the readiness report."""

from pydantic import Field

from starpulse.contracts.api._base import _Api
from starpulse.contracts.values.store_values import CheckStatus


class ContractCheck(_Api):
    """One check of the contract between the config and the machines' DAG cues."""

    check: str = Field(description="`cue:<dag>` or `repo:<name>`.")
    status: CheckStatus = Field(description="How it came out: `fail` breaks the contract, `warn` is worth a look.")
    reason: str = Field(description="What the check found.")


class ContractReport(_Api):
    """The contract checks `starpulse doctor` runs; `ok` is false when any fails."""

    ok: bool = Field(description="Whether no check failed; a warning leaves it true.")
    checks: list[ContractCheck] = Field(description="Each check made; empty when there was nothing to check.")


class ReadyComponent(_Api):
    """One part of the server `/api/v1/health` judges."""

    ready: bool = Field(description="Whether this part can do its work.")
    detail: str = Field(description="What was found of it, which for a part not ready says why.")


class ReadyReport(_Api):
    """Whether the server can serve the board; `components` names `store`, `board`, `writer` and `contexts`, and the route
    answers 503 with this body when any is not ready. `migration` names a `starpulse migrate` holding the store's write
    lock."""

    ready: bool = Field(description="Whether the server can serve the board: true when every component is ready.")
    components: dict[str, ReadyComponent] = Field(
        description="Each part judged, by name: `store`, `board`, `writer` and `contexts`."
    )
    migration: str | None = Field(
        None, description="The `starpulse migrate` that holds the store's write lock; null when none does."
    )
