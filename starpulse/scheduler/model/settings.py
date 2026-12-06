"""The settings Admin sets on the scheduler, read together from where each is kept."""

from typing import Any

from starpulse.scheduler.model.capacity_limits import KEY as CAPACITY_LIMITS_KEY
from starpulse.scheduler.model.capacity_limits import CapacityLimitSetting
from starpulse.scheduler.model.full_accounts import KEY as FULL_ACCOUNTS_KEY
from starpulse.scheduler.model.full_accounts import FullAccountsSetting
from starpulse.scheduler.model.harness_setting import KEY as HARNESS_KEY
from starpulse.scheduler.model.harness_setting import HarnessSetting
from starpulse.scheduler.model.quiet_hours import KEY as QUIET_HOURS_KEY
from starpulse.scheduler.model.quiet_hours import QuietHoursSetting
from starpulse.scheduler.model.session_caps import KEY as SESSION_CAPS_KEY
from starpulse.scheduler.model.session_caps import SessionCapSetting
from starpulse.scheduler.model.toggle import KEY as TOGGLE_KEY
from starpulse.scheduler.model.toggle import Toggle

#: The worker state `serve` writes after a setting, which wakes whatever runs under it.
WAKE = "scheduler.wake"

#: The keys the settings are kept under, for a caller reading them together (`EventLog.holding`).
SETTINGS = (TOGGLE_KEY, HARNESS_KEY, QUIET_HOURS_KEY, SESSION_CAPS_KEY, CAPACITY_LIMITS_KEY, FULL_ACCOUNTS_KEY)


def admin_settings(
    toggle: Toggle,
    harness: HarnessSetting,
    quiet_hours: QuietHoursSetting,
    session_caps: SessionCapSetting,
    capacity_limits: CapacityLimitSetting,
    full_accounts: FullAccountsSetting,
) -> dict[str, Any]:
    """The switch, the harness, the quiet hours and the overrides of `starpulse.toml`, None where none is set."""
    selected = harness.get()
    return {
        "autopilot": toggle.get(),
        "harness": selected,
        "fullAccounts": full_accounts.get(),
        "quietHours": quiet_hours.state(),
        "sessionCap": session_caps.get(selected),
        "cpuLimit": capacity_limits.get("cpu"),
        "memoryLimit": capacity_limits.get("memory"),
    }
