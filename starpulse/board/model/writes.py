"""What a board write records and returns: who made it, the event and request it answers, and its `Written` result."""

from collections.abc import Callable, Generator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, NamedTuple

__all__ = [
    "AGENT",
    "ANONYMOUS",
    "COMMENT_CAP",
    "ENGINE_WRITERS",
    "FLAGGED",
    "HELD",
    "MERGE_EVIDENCE",
    "ONE_SPEC",
    "OPERATOR",
    "TASK_ACTOR",
    "LaneRequest",
    "Unmade",
    "Written",
    "answers_waits",
    "awaited",
    "awaiting",
    "chain_depth",
    "chained",
    "handing",
    "lane_request",
    "moved_by",
    "moving_event",
    "request_settled",
    "requesting",
    "settling",
    "wait_refusal",
]

#: The rule that refuses a second open `specification` of one milestone, where the board keeps one.
ONE_SPEC = "one_spec"
#: Who the page acts for, which it names on every write it makes.
OPERATOR = "operator"
#: The most characters one board comment holds: the agent CLI refuses a longer one, and the task actor clips its own.
COMMENT_CAP = 4000
#: What a close comment of merge evidence starts with; a board writes the same one once per task.
MERGE_EVIDENCE = "Closed on merge evidence:"
#: What a hold comment starts with; a board does not repeat the task's latest one, so a restart writes nothing new.
HELD = "Held from Ready:"
#: What a flag comment starts with: a Waiting task nothing can release; a board does not repeat the task's latest one.
FLAGGED = "Flagged in Waiting:"
#: Who a session's write is made by when it names no actor.
AGENT = "agent"
#: Who a write is made by when it names no actor and no session: never the operator.
ANONYMOUS = "anonymous"
#: The task actor, who writes the moves no agent or operator makes (`actor.adapters.inbound.task_actor.ACTOR`).
TASK_ACTOR = "starpulse/task-actor"
#: Every component of an engine that runs the task actor: a store written before one was retired names it as a writer, so
#: the machine that does is warned about when it boots, not refused, until the policy chain's next migration drops it.
ENGINE_WRITERS = "starpulse/*"


_MOVING: ContextVar[str] = ContextVar("moving_event", default="")


@contextmanager
def moved_by(event: str) -> Generator[None]:
    """Name `event` as what makes the lane moves written inside, which the task's History records with each."""
    token = _MOVING.set(event)
    try:
        yield
    finally:
        _MOVING.reset(token)


_CHAIN: ContextVar[int] = ContextVar("policy_chain_depth", default=0)


@contextmanager
def chained(depth: int) -> Generator[None]:
    """Name `depth` as how many policy actions led to the writes made inside, which each Event records."""
    token = _CHAIN.set(depth)
    try:
        yield
    finally:
        _CHAIN.reset(token)


def chain_depth() -> int:
    """The depth `chained` names, 0 outside one: a write no policy action caused."""
    return _CHAIN.get()


def moving_event() -> str:
    """The event `moved_by` names, empty outside one."""
    return _MOVING.get()


class LaneRequest(NamedTuple):
    """A request for the task actor to move or freeze the task, which the write made inside `requesting` records as one
    `LaneRequested` Event of the task's History, and which the actor reads back with the stream `version` that records it."""

    kind: str
    by: str
    reason: str
    lane: str = ""
    version: int = 0


_REQUESTING: ContextVar[LaneRequest | None] = ContextVar("lane_request", default=None)
_CHECKING: ContextVar[Mapping[str, Any] | None] = ContextVar("checked_request", default=None)
_AWAITING: ContextVar[tuple[Mapping[str, list[str]], Callable[[dict[str, Any]], Exception]]] = ContextVar("awaited")
_PARKING: ContextVar[Mapping[str, Any] | None] = ContextVar("park", default=None)
_SETTLING: ContextVar[int | None] = ContextVar("lane_request_settled", default=None)
_NOTING: ContextVar[tuple[str, str] | None] = ContextVar("park_note", default=None)
_HANDING: ContextVar[list[LaneRequest] | None] = ContextVar("handed", default=None)
_ANSWERING: ContextVar[tuple[str, list[dict[str, Any]]] | None] = ContextVar("answered_task", default=None)


@contextmanager
def checking(request: Mapping[str, Any]) -> Generator[None]:
    """Make the edit inside one that the store's writer checks as `request` asks, over the task as it stands."""
    token = _CHECKING.set(request)
    try:
        yield
    finally:
        _CHECKING.reset(token)


def checked_request() -> Mapping[str, Any] | None:
    """The request `checking` names, None outside one."""
    return _CHECKING.get()


@contextmanager
def awaiting(waits: Mapping[str, list[str]], refusal: Callable[[dict[str, Any]], Exception]) -> Generator[None]:
    """Make the write inside one that adds `waits` (`tasks`, `needs`, `events` or `depends`), which the store's writer
    checks again over the store as it stands; `refusal` makes the error to raise of the writer's answer refusing one."""
    token = _AWAITING.set((waits, refusal))
    try:
        yield
    finally:
        _AWAITING.reset(token)


def awaited() -> Mapping[str, list[str]]:
    """The waits `awaiting` names, empty outside one."""
    held = _AWAITING.get(None)
    return held[0] if held else {}


def answers_waits() -> bool:
    """Whether an `awaiting` encloses the write, one that names no waits included."""
    return _AWAITING.get(None) is not None


def wait_refusal(answer: dict[str, Any]) -> Exception:
    """The error the enclosing `awaiting` makes of the writer's `answer`; only inside one, which sends the waits."""
    return _AWAITING.get()[1](answer)


@contextmanager
def handing() -> Generator[list[LaneRequest]]:
    """Gather each request the writes inside make of the task actor."""
    made: list[LaneRequest] = []
    token = _HANDING.set(made)
    try:
        yield made
    finally:
        _HANDING.reset(token)


@contextmanager
def answering(attention: str) -> Generator[list[dict[str, Any]]]:
    """Have the store's writer answer each write inside with its Task as the write leaves it, `attention` the lane that
    draws an ask. Yields what it answered, for `BoardFeed.answered_task` to read: nothing where no writer serves."""
    answers: list[dict[str, Any]] = []
    token = _ANSWERING.set((attention, answers))
    try:
        yield answers
    finally:
        _ANSWERING.reset(token)


def task_asked() -> str | None:
    """The lane `answering` names, None outside one."""
    return None if (asked := _ANSWERING.get()) is None else asked[0]


def answer_task(answered: dict[str, Any] | None) -> None:
    """Gather the Task the writer answered, if any, for the enclosing `answering`."""
    if answered and (asked := _ANSWERING.get()) is not None:
        asked[1].append(answered)


@contextmanager
def parking(park: Mapping[str, Any]) -> Generator[None]:
    """Make the edit inside the `park` the store's writer judges and plans over the task as it stands."""
    token = _PARKING.set(park)
    try:
        yield
    finally:
        _PARKING.reset(token)


def park_request() -> Mapping[str, Any] | None:
    """The park `parking` names, None outside one."""
    return _PARKING.get()


def hand(request: LaneRequest) -> None:
    """Gather `request`, which a write made of the task actor, for the enclosing `handing`."""
    if (handed := _HANDING.get()) is not None:
        handed.append(request)


@contextmanager
def requesting(request: LaneRequest) -> Generator[None]:
    """Make the write inside the `request` it records."""
    hand(request)
    token = _REQUESTING.set(request)
    try:
        yield
    finally:
        _REQUESTING.reset(token)


def lane_request() -> LaneRequest | None:
    """The request `requesting` names, None outside one."""
    return _REQUESTING.get()


@contextmanager
def noting(task: str, text: str) -> Generator[None]:
    """Make the write of `task` inside one that also leaves `text` as its last comment, marked as its park note."""
    token = _NOTING.set((task, text))
    try:
        yield
    finally:
        _NOTING.reset(token)


def noted(task: str) -> str | None:
    """The park note `noting` names for `task`, None outside one."""
    held = _NOTING.get()
    return held[1] if held and held[0].casefold() == task.casefold() else None


@contextmanager
def settling(version: int) -> Generator[None]:
    """Make the write inside answer the request of stream version `version` without a lane move, which the History records."""
    token = _SETTLING.set(version)
    try:
        yield
    finally:
        _SETTLING.reset(token)


def request_settled() -> int | None:
    """The request version `settling` names, None outside one."""
    return _SETTLING.get()


class Raced(RuntimeError):
    """A write that failed for a lost race (the database locked, or the task edited after it was judged): the operation
    that raised it runs again, judged anew, and what waits on it stays unacked until it has."""


class Unmade(Exception):
    """The store's writer refused a write of the batch's request `request`, so none of the batch landed: `refused` is the
    wait it refuses, or `invalid` why it refuses the write."""

    def __init__(self, request: int, refused: dict[str, Any] | None, invalid: dict[str, Any] | None) -> None:
        super().__init__(request)
        self.request, self.refused, self.invalid = request, refused, invalid


def locked(text: str) -> bool:
    """Whether `text`, a raised error or a refusal that carries one, says SQLite found the database locked: no fault of the
    change written, so it is tried again, never refused."""
    return "database is locked" in text


class Written(NamedTuple):
    """What a board writer did with a status change: `output` is its response, or its refusal and the `skill` that satisfies it.

    `unavailable` marks a board with no writer at all, which is no refusal of this change but of every one."""

    ok: bool
    output: str = ""
    skill: str = ""
    unavailable: bool = False
    advice: str = ""
    """What the writer tells the mover about the task now it is moved (a routing profile); empty when it has nothing to say."""
    lane: str | None = None
    """The lane the write put the task in, in the board's spelling; unset when it moved none (a note, a refusal, or a
    board that does not say), and the server then records nothing for it: the board's watch records the placement."""
    at: float | None = None
    """When the write put the task there, in epoch seconds; set with `lane`."""
    changed: tuple[str, ...] = ()
    """The record fields a `checking` edit changed."""
    parked: Mapping[str, Any] | None = None
    """What a parked task was before the write, its `state`, `assignee` and `dependencies`; unset for any other write."""
    uuid: str = ""
    """The UUID a create minted for the item it stored; empty for any other write."""
    lint: bool = False
    transient: bool = False
    """The write found the database locked, or the task changed after it was judged: no refusal of the change, so the task stays put."""
    """Whether a declared guard refused the write: a defect in the task record an editor of the record repairs."""
    warnings: tuple[str, ...] = ()
    """The reasons of the lane rules the write broke and landed anyway, which only an operator's move may; empty for a clean write."""
    version: str = ""
    """What an audit judged the write over, to pass back as `over`; empty for a write that landed."""
    rule: str = ""
    """The `key` of the guard rule that refused the write, never its text; empty for a refusal no rule made."""
