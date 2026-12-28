"""The autopilot's switch, tallies and last capacity sample, and the incidents holding Ready work, as series on the server's `/metrics`.

Each is read from the store, the `state` bucket or the board feed on every scrape, so a server that does not run the loop shows
the same counts the loop kept there. The ended runs' series (`run_metrics`) reach `/metrics` from the loop's process.
"""

from starpulse.board.model.board_feed import BoardFeed
from starpulse.event_log.asks import start_requests
from starpulse.event_log.log.event_log import EventLog
from starpulse.event_log.state import kept
from starpulse.event_log.state.bucket import Bucket
from starpulse.scheduler.adapters.loop import GATE_TALLY_KEY, TALLY_KEY
from starpulse.scheduler.model.admission import GATES, holding
from starpulse.scheduler.model.state import SchedulerState


def autopilot_exposition(log: EventLog, state: Bucket) -> str:
    """The `starpulse_autopilot_*` series the loop's process does not count, as exposition text."""
    tally = kept.load(state, TALLY_KEY) or {}
    gate_tally = kept.load(state, GATE_TALLY_KEY) or {}
    at = log.scheduler_settings().enabled_on
    switched = at.timestamp() if at else 0
    sample = SchedulerState(state).sample()
    held = start_requests.waiting(state).values()
    sampled = int(sample[1]) if sample else 0
    since: dict[str, int] = {}
    # one series a verb: the oldest start waiting since the last sample, which the not-sampling alert reads, else the oldest
    for row in sorted(held, key=lambda row: (int(row["at"]) <= sampled, row["at"])):
        since.setdefault(row["verb"], int(row["at"]))
    return "\n".join(
        [
            "# HELP starpulse_autopilot_enabled Whether the autopilot switch is on (1) or off (0).",
            "# TYPE starpulse_autopilot_enabled gauge",
            f"starpulse_autopilot_enabled {int(log.scheduler_settings().enabled)}",
            "# HELP starpulse_autopilot_switch_changed_timestamp_seconds Unix time the autopilot switch was last written.",
            "# TYPE starpulse_autopilot_switch_changed_timestamp_seconds gauge",
            f"starpulse_autopilot_switch_changed_timestamp_seconds {int(switched)}",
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
            "# HELP starpulse_autopilot_held_starts Session starts waiting for room, by verb.",
            "# TYPE starpulse_autopilot_held_starts gauge",
            *(
                f'starpulse_autopilot_held_starts{{verb="{verb}"}} {sum(row["verb"] == verb for row in held)}'
                for verb in start_requests.VERBS
            ),
            "# HELP starpulse_autopilot_held_start_since_timestamp_seconds When the oldest start of a verb held since "
            "the last capacity sample was first refused, else the oldest of all.",
            "# TYPE starpulse_autopilot_held_start_since_timestamp_seconds gauge",
            *(
                f'starpulse_autopilot_held_start_since_timestamp_seconds{{verb="{verb}"}} {at}'
                for verb, at in sorted(since.items())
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
