"""Which of a harness's accounts takes the next session, by the stored choice."""

from collections.abc import Callable, Collection, Sequence

from starpulse.contracts.sessions.account_pick import AccountChoice, AccountRule
from starpulse.sessions.ports.harness import Account, AccountUsage

#: The used percentage at which closest refresh gives an account way to one with every window under it.
_PREFERRED_UNDER = 95.0


def own_choice(stored: AccountChoice, account: str) -> AccountChoice:
    """The choice a task kept to `account` is judged by: the stored one when it is a manual target naming it, else the
    default, which takes no round robin turn."""
    named = stored.rule is AccountRule.MANUAL_TARGET and stored.target == account
    return stored if named else AccountChoice()


def resume_takes_full(choice: AccountChoice, allow_full: bool) -> bool:
    """Whether a task that has had a session may take an account out of usage: only a manual target may be one."""
    return allow_full and choice.rule is AccountRule.MANUAL_TARGET


def pick_account(
    accounts: Sequence[Account],
    refusing: Collection[str],
    usage: Callable[[Account], AccountUsage],
    choice: AccountChoice,
    allow_full: bool,
) -> Account | None:
    """The account of `accounts`, one harness's in their listed order, that takes the next session, else None.
    `refusing` names those that take none whatever `allow_full` says; a full one is taken only with `allow_full`, and
    under any rule but manual target only when no other has room."""
    used = {account.name: usage(account) for account in accounts if account.name not in refusing}
    open_ = [account for account in accounts if account.name in used]
    if choice.rule is AccountRule.MANUAL_TARGET:
        target = next((account for account in open_ if account.name == choice.target), None)
        return target if target and (allow_full or not used[target.name].full) else None
    room = [account for account in open_ if not used[account.name].full]
    pool = room or (open_ if allow_full else [])
    if not pool:
        return None
    if choice.rule is AccountRule.ROUND_ROBIN:
        names = [account.name for account in accounts]
        after = names.index(choice.turn) + 1 if choice.turn in names else 0
        return next(account for account in [*accounts[after:], *accounts[:after]] if account in pool)
    if choice.rule is AccountRule.HIGH_WATER:
        under = (account for account in pool if used[account.name].used < choice.high_water_percent)
        return next(under, pool[0])
    if not room:
        return pool[0]
    return min(room, key=lambda a: (used[a.name].used >= _PREFERRED_UNDER, used[a.name].resets))
