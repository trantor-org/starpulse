"""The readers whose place in the events stream survives a restart, by name, and the streams each reads.

Each name is a durable consumer declared with the events stream in every process, so it exists before the first
publish and holds what its reader did not ack while the reader is down. A reader that rebuilds its state from elsewhere
is `live` instead and is not listed.
"""

from starpulse.event_log import changes, lane_events

#: Slice Health's follower of the lane stream.
SLICE_METRICS = "slice-metrics"
#: The board-flow series' follower of the lane stream.
BOARD_FLOW = "board-flow"


def flow_aggregates(stream: str) -> str:
    """The flow aggregates' durable reader of `stream`."""
    return f"flow-aggregates-{stream.replace(':', '-')}"


#: The task actor's follower of the moments a policy binds to (`moments.STREAM` and `events.MOVES_STREAM`), acked as each
#: moment's actions are taken.
MOMENTS = "policy-moments"

#: The task actor's consumer of the changes to the facts it waits on (`changes` and `events.MOVES_STREAM`), acked as
#: each is handled.
TASK_ACTOR = "task-actor"
#: The task actor's follower of the machine events a parked task waits on.
UNTIL = "task-actor-until"

#: The streams the Delivery worker applies to its pull request store: machine events, and the CI jobs.
PULL_STREAMS = ("machine:events", "ci:jobs")


def pull_events(stream: str) -> str:
    """The Delivery worker's durable reader of one of `PULL_STREAMS`."""
    return f"pull-events-{stream}"


#: The streams a board feed that keeps its state follows: the task verdicts.
FEED_STREAMS = ("task:verdicts",)


def board_feed(stream: str) -> str:
    """The durable reader of one of `FEED_STREAMS`."""
    return f"board-feed-{stream}"


#: The bridge's publisher of each entry to the agents' subjects.
BRIDGE = "bridge"
BRIDGE_STREAMS = ("board:lanes", "machine:events", "board:claims", "runs:pipelines")

DURABLE: dict[str, tuple[str, ...]] = {
    SLICE_METRICS: (lane_events.STREAM,),
    BOARD_FLOW: (lane_events.STREAM,),
    **{flow_aggregates(stream): (stream,) for stream in (lane_events.STREAM, "machine:events")},
    **{board_feed(stream): (stream,) for stream in FEED_STREAMS},
    MOMENTS: ("task:moments", "machine:moves"),
    TASK_ACTOR: (changes.TASKS, changes.PULLS, changes.POLICY, changes.CHECKS, "machine:moves"),
    UNTIL: ("machine:events",),
    BRIDGE: BRIDGE_STREAMS,
    **{pull_events(stream): (stream,) for stream in PULL_STREAMS},
}

#: The consumers of readers that no longer run, deleted as the stream is declared: one left on the server is never acked,
#: so it holds every message it filters and counts as lagging.
RETIRED = (
    "projector",
    "conformance-board:lanes",
    "conformance-machine:events",
    "bridge-down-incidents",
    "board-feed-runs:events",
)
