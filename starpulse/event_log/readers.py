"""The readers whose place in the events stream survives a restart, by name, and the streams each reads.

Each name is a durable consumer declared with the events stream in every process, so it exists before the first
publish and holds what its reader did not ack while the reader is down. A reader that rebuilds its state from elsewhere
is `live` instead and is not listed.
"""

from starpulse.event_log import lane_events

#: Slice Health's follower of the lane stream.
SLICE_METRICS = "slice-metrics"
#: The board-flow series' follower of the lane stream.
BOARD_FLOW = "board-flow"

#: The task actor's follower of the moments a policy binds to (`moments.STREAM` and `events.MOVES_STREAM`), acked as each
#: moment's actions are taken.
MOMENTS = "policy-moments"

#: The streams the Delivery worker applies to its pull request store: machine events, and the CI jobs.
PULL_STREAMS = ("machine:events", "ci:jobs")


def pull_events(stream: str) -> str:
    """The Delivery worker's durable reader of one of `PULL_STREAMS`."""
    return f"pull-events-{stream}"


#: The streams a board feed that keeps its state follows: the pushed runs.
FEED_STREAMS = ("runs:events", "task:verdicts")


def board_feed(stream: str) -> str:
    """The durable reader of one of `FEED_STREAMS`."""
    return f"board-feed-{stream}"


#: The bridge's publisher of each entry to the agents' subjects.
BRIDGE = "bridge"
BRIDGE_STREAMS = ("board:lanes", "machine:events", "board:claims", "runs:pipelines")

DURABLE: dict[str, tuple[str, ...]] = {
    SLICE_METRICS: (lane_events.STREAM,),
    BOARD_FLOW: (lane_events.STREAM,),
    **{board_feed(stream): (stream,) for stream in FEED_STREAMS},
    MOMENTS: ("task:moments", "machine:moves"),
    BRIDGE: BRIDGE_STREAMS,
    **{pull_events(stream): (stream,) for stream in PULL_STREAMS},
}

#: The consumers of readers that no longer run, deleted as the stream is declared: one left on the server is never acked,
#: so it holds every message it filters and counts as lagging.
RETIRED = ("projector", "conformance-board:lanes", "conformance-machine:events")
