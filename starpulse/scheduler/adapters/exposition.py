"""The autopilot's switch, ledger, tallies and last capacity sample, and the incidents holding Ready work, as series on the server's `/metrics`.

Each is read from the store or the board feed on every scrape, so a server that does not run the loop shows the same counts the loop
wrote there.
"""

from sqlalchemy import func, select

from starpulse.board.model.board_feed import BoardFeed
from starpulse.event_log import start_requests
from starpulse.event_log.event_log import EventLog
from starpulse.event_log.tables import scheduler_runs
from starpulse.scheduler.adapters.loop import GATE_TALLY_KEY, TALLY_KEY
from starpulse.scheduler.model.admission import GATES, holding
from starpulse.scheduler.model.state import SchedulerState
from starpulse.scheduler.model.toggle import KEY as SWITCH_KEY


def autopilot_exposition(log: EventLog) -> str:
    """The `starpulse_autopilot_*` series as exposition text."""
    with log.engine.connect() as db:
        runs = db.execute(select(func.count()).select_from(scheduler_runs)).scalar() or 0
    tally = log.state(TALLY_KEY)[1] or {}
    gate_tally = log.state(GATE_TALLY_KEY)[1] or {}
    switched = log.setting_updated_at(SWITCH_KEY) or 0
    sample = SchedulerState(log).sample()
    granted = start_requests.admitted(log)
    held = {task: row for task, row in sorted(start_requests.wanted(log).items()) if granted.get(task) != row["at"]}
    return "\n".join(
        [
            "# HELP starpulse_autopilot_enabled Whether the autopilot switch is on (1) or off (0).",
            "# TYPE starpulse_autopilot_enabled gauge",
            f"starpulse_autopilot_enabled {int(log.setting(SWITCH_KEY) is True)}",
            "# HELP starpulse_autopilot_switch_changed_timestamp_seconds Unix time the autopilot switch was last written.",
            "# TYPE starpulse_autopilot_switch_changed_timestamp_seconds gauge",
            f"starpulse_autopilot_switch_changed_timestamp_seconds {int(switched)}",
            "# HELP starpulse_autopilot_ledger_runs Rows in the StarPulse autopilot run ledger.",
            "# TYPE starpulse_autopilot_ledger_runs gauge",
            f"starpulse_autopilot_ledger_runs {runs}",
            "# HELP starpulse_autopilot_decisions_total Admission verdicts the autopilot has logged.",
            "# TYPE starpulse_autopilot_decisions_total counter",
            *(
                f'starpulse_autopilot_decisions_total{{verdict="{verdict}"}} {tally.get(verdict, 0)}'
                for verdict in ("admitted", "refused")
            ),
            "# HELP starpulse_autopilot_gate_decisions_total Tasks each admission gate passed (admitted) or bound on (refused).",
            "# TYPE starpulse_autopilot_gate_decisions_total counter",
            *(
                f'starpulse_autopilot_gate_decisions_total{{gate="{gate}",verdict="{verdict}"}} '
                f"{gate_tally.get(f'{gate}/{verdict}', 0)}"
                for gate in GATES
                for verdict in ("admitted", "refused")
            ),
            "# HELP starpulse_autopilot_held_starts Starts the task actor wants that the session gate has not admitted, by verb.",
            "# TYPE starpulse_autopilot_held_starts gauge",
            *(
                f'starpulse_autopilot_held_starts{{verb="{verb}"}} {sum(row["verb"] == verb for row in held.values())}'
                for verb in start_requests.VERBS
            ),
            "# HELP starpulse_autopilot_held_start_since_timestamp_seconds When each held start was first wanted.",
            "# TYPE starpulse_autopilot_held_start_since_timestamp_seconds gauge",
            *(
                f'starpulse_autopilot_held_start_since_timestamp_seconds{{task="{task}",verb="{row["verb"]}"}} {int(row["at"])}'
                for task, row in held.items()
            ),
            "# HELP starpulse_autopilot_sampled_timestamp_seconds When the scheduler last sampled capacity.",
            "# TYPE starpulse_autopilot_sampled_timestamp_seconds gauge",
            *([f"starpulse_autopilot_sampled_timestamp_seconds {int(sample[1])}"] if sample else []),
            "",
        ]
    )


def incident_hold_exposition(feed: BoardFeed, lane: str) -> str:
    """When each open incident that holds work of `lane` opened, as exposition text; one holding none has no series."""
    owners = feed.open_incidents()
    held = holding(feed.scheduled_tasks(), lane, owners)
    return "\n".join(
        [
            "# HELP starpulse_incident_hold_since_timestamp_seconds When each open incident now holding Ready work opened.",
            "# TYPE starpulse_incident_hold_since_timestamp_seconds gauge",
            *(
                f'starpulse_incident_hold_since_timestamp_seconds{{owner="{owner["id"]}"}} {int(owner["incident"]["at"])}'
                for owner in held
            ),
            "",
        ]
    )
