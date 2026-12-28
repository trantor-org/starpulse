"""`/api/v1/accounts`: each account in settings and whether its route answers."""

from typing import Any, Literal

from pydantic import AwareDatetime, Field

from starpulse.contracts.requests.refusals import Sent as _Api
from starpulse.contracts.sessions.harness import Harness
from starpulse.contracts.values.store_values import Ability, AccountState


class AccountV1(_Api):
    """An account in settings, and its state."""

    name: str = Field(description="What a session's row records as its account.")
    harness: Harness
    adapter: Literal["herdr", "ssh"] | None = Field(
        None,
        description="The multiplexer adapter. Absent on an account that launches nothing, whose sessions a person opens.",
    )
    reach: str | None = Field(
        None, description="How the adapter reaches the account, without a secret: a socket path, or user@host:port."
    )
    usageMeter: str | None = Field(None, description="Accounts that are one login name one meter.")
    sessionLimit: int | None = Field(None, description="The account's own limit, at most the board's total.")
    liveSessions: int
    state: AccountState
    downReason: str | None = Field(None, description="A short reason. The full error is in the log.")
    downSince: AwareDatetime | None = None
    usage: dict[str, Any] | None = Field(None, description="The last usage reported for the account's meter.")
    abilities: list[Ability] | None = None


class AccountsV1(_Api):
    """The accounts in settings, in the order listed."""

    items: list[AccountV1]
