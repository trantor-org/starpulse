"""What the actor holds about its open tasks that the board rebuilds at start: indexes, not memory of a decision."""

#: The parts of a task's record the actor re-derives on (`_view`); the last is its milestone, the one before it the
#: fix tasks its ask names.
View = tuple[
    str,
    tuple[str, ...],
    tuple[str, ...],
    tuple[tuple[bool, str | None, str | None], ...],
    str,
    tuple[tuple[str, str], ...],
    str | None,
    tuple[str, ...],
    tuple[str, ...],
    tuple[str, ...],
    str,
]


class Index:
    """Each open task's lane, dependencies and pull requests as the actor last saw them, the tasks citing each pull request,
    the dates each task waits on, and what each pull request last read as, so a refresh that changed nothing derives
    nothing. The start rebuilds all of it from the board and the pull request store."""

    def __init__(self, store_rev: int) -> None:
        self.seen: dict[str, View] = {}
        self.by_pr: dict[str, set[str]] = {}
        self.dates: dict[str, tuple[str, ...]] = {}
        self.pull_states: dict[str, tuple[str, str | None, bool, str, str, str, str, int, bool, bool]] = {}
        #: Each task's row version as its last record change read it, with the digest of its memory there.
        self.memories: dict[str, tuple[int, str]] = {}
        self.store_rev = store_rev


class Watching:
    """The event subjects each gated task waits on and the tasks waiting on each subject, rebuilt from the start criteria
    of the board's tasks: what a task in a gated lane waits for, and which event releases it."""

    def __init__(self) -> None:
        #: A task -> the commit each subject it waits on must contain.
        self.commits: dict[str, dict[str, str]] = {}
        #: A task -> the subjects whose park accepts an event recorded before it.
        self.accepts: dict[str, frozenset[str]] = {}
        #: The event subjects each gated task waits on, and for each subject the tasks waiting on it.
        self.subjects: dict[str, tuple[str, ...]] = {}
        self.until: dict[str, set[str]] = {}
        #: A task -> when it entered the lane that gates it.
        self.parked: dict[str, float] = {}
        #: The subjects of each gated task's gate that an event, or a last event at its park, has announced.
        self.heard: dict[str, set[str]] = {}
