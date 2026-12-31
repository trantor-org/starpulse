"""Which account takes the next session: columns of `scheduler_settings`, closest refresh until a write says else."""

from starpulse.contracts.sessions.account_pick import AccountChoice, AccountRule, OutOfUsage
from starpulse.event_log.log.event_log import EventLog


class AccountPickSetting:
    """The choice in the store. An unreadable one raises, so no start replaces a stored choice with the default."""

    def __init__(self, log: EventLog) -> None:
        self.log = log

    def get(self) -> AccountChoice:
        kept = self.log.scheduler_settings()
        return AccountChoice(
            kept.account_rule,
            kept.account_high_water_percent,
            kept.account_target,
            kept.account_turn,
            kept.account_out_of_usage,
        )

    def set(
        self,
        rule: AccountRule | None = None,
        high_water_percent: int | None = None,
        target: str | None = None,
        out_of_usage: OutOfUsage | None = None,
    ) -> None:
        """Keep each of these that is given, leaving the others."""
        named = {
            "account_rule": rule,
            "account_high_water_percent": high_water_percent,
            "account_target": target,
            "account_out_of_usage": out_of_usage,
        }
        self.log.put_scheduler_settings(**{name: value for name, value in named.items() if value is not None})

    def took(self, account: str) -> None:
        """Keep `account` as the one round robin took last."""
        self.log.put_scheduler_settings(account_turn=account)
