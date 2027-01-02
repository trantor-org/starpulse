"""`/api/v1/accounts`: each account in settings and whether its route answers."""

from typing import Any, Literal
from uuid import UUID

from pydantic import AwareDatetime, Field

from starpulse.contracts.api._base import _Api
from starpulse.contracts.sessions.harness import Harness
from starpulse.contracts.values.store_values import Ability, AccountState


class AccountV1(_Api):
    """An account in settings, and its state."""

    id: UUID = Field(description="The UUID of its row. Output only.", json_schema_extra={"readOnly": True})
    name: str = Field(description="What a session's row records as its account.")
    harness: Harness = Field(description="The program the account's sessions run in, such as `claude-code`.")
    adapter: Literal["herdr", "ssh"] | None = Field(
        None,
        description="The multiplexer adapter. Absent on an account that launches nothing, whose sessions a person opens.",
    )
    reach: str | None = Field(
        None,
        description="How the adapter reaches the account, without a secret: a socket path, or user@host:port. Absent "
        "when it names none.",
    )
    usageMeter: str | None = Field(
        None, description="The meter its usage counts on: accounts that are one login name one meter. Absent for none."
    )
    sessionLimit: int | None = Field(
        None, description="The account's own limit, at most the board's total; absent when it has none of its own."
    )
    liveSessions: int = Field(description="How many sessions that hold a task run on it now.")
    state: AccountState = Field(description="`down` when StarPulse's last try to reach it failed, else `up`.")
    downReason: str | None = Field(
        None, description="Why it is down, in short, the full error being in the log; absent while up."
    )
    downSince: AwareDatetime | None = Field(None, description="When it went down; absent while it is up.")
    usage: dict[str, Any] | None = Field(
        None, description="The last usage reported for the account's meter; absent before any."
    )
    abilities: list[Ability] | None = Field(
        None,
        description="What StarPulse can do with a session of its harness: `launch` opens one, `stop` ends it, `freeze` "
        "halts and resumes it, `watch` follows it, `push` sends it a message. Absent when it can do none.",
    )


class AccountsV1(_Api):
    """The accounts in settings, in the order listed."""

    accounts: list[AccountV1] = Field(description="Every account; empty when settings name none.")
