"""The task actor's fact functions: a pure derivation over the lane checks, reading and writing through `TaskFacts`.

A fact function answers `(proof, comment)` when the fact holds for a task, else None. It imports nothing that does I/O:
every read of the board, the pull request store, the holder probe or the actor's own memory is a `TaskFacts` read,
and every effect (a hold comment, the unsettled flag, the pin and held sets) a `TaskFacts` command, so the actor's
adapter alone touches the world (ADR Every Task State Re-Derives on One Trigger Set Through the Task Actor).
"""

from collections.abc import Callable, Collection, Mapping, Sequence
from datetime import UTC, datetime, timedelta, timezone
from typing import Any, NamedTuple, Protocol

from starpulse.board.model import start_criteria
from starpulse.board.model.acceptance import RENDER_APPROVAL, resolved, struck, worded
from starpulse.board.model.acceptance import open_criteria as unresolved
from starpulse.board.model.markdown import attention_ask, close_comment
from starpulse.board.model.writes import HELD, MERGE_EVIDENCE, LaneRequest
from starpulse.contracts.operator_ask import (
    SPENT_NUDGE,
    SPENT_REFUSAL,
    SPENT_RESUME,
    Lift,
    OperatorAsk,
    StuckMark,
    render,
)

#: The question that ends the `## Needs attention` reason of a task the actor moves there on a pull request fact.
ATTENTION_QUESTION = "Fix it on the task branch and redeliver, or rescope?"
#: The options and ask of every actor park that gives no question of its own: the no-progress escalation among them.
DEFAULT_OPTIONS = ("resume it by hand", "rescope the task")
DEFAULT_ASK = "Which?"
DONE_HELD = "Held from Done:"
#: The opening of the comment the actor writes as it pins a dispatched session.
DISPATCHED_NOTE = "Dispatched:"
#: The opening of the comment that answers an archive request whose pull request merged.
ARCHIVE_DROPPED = "Archive request dropped:"
#: The opening of the comment that answers a landed-elsewhere request that closes nothing.
LANDED_REFUSED = "Landed-elsewhere request refused:"
#: The opening of the comment the actor makes as it moves an answered task on.
ANSWERED_NOTE = "Answered:"
#: The opening of the reason the task actor gives a task it parks on a failed step, a refused write or an illegal move.
FAULT = "Task actor fault:"
#: The line under that reason: how the operator leaves Needs attention once the cause is fixed.
FAULT_NEXT = "Fix the cause, then move the task back to In Progress; the actor does not retry it."
#: Why an open pull request is held from Review: the task has a criterion it still owes.
OPEN_CRITERIA_HOLD = "has open criteria"
#: The pull request states that end a pull request.
TERMINAL = ("MERGED", "CLOSED")
#: A service level expectation counts in days; a deadline is in seconds.
DAY_S = 86_400.0
#: The zone the clock times of a comment name.
PHOENIX = timezone(timedelta(hours=-7), "MST")

Agent = dict[str, Any]
Held = tuple[Any, str | OperatorAsk | StuckMark] | None


class Roles(Protocol):
    """The lanes of the board's machine a fact names by role."""

    ready: str
    waiting: str
    working: str
    review: str
    attention: str
    done: str
    final: str | None


SESSION_ENDED = "SESSION_ENDED"
#: A session a dispatch replaced, or one ended in a lane that ends sessions: its lease ends, and no holder is lost.
SESSION_REPLACED = "SESSION_REPLACED"
SESSION_DISPATCHED = "SESSION_DISPATCHED"
SESSION_SETTLED = "SESSION_SETTLED"
#: The resumes or wakes a task's holder is owed at one progress: a loss after it parks the task.
ONE_RESUME = 1
#: Resumes a working holder gets in one phase with no phase-final event before its next loss parks the task, however
#: much progress each session made, so a holder that keeps ending mid-phase is bounded.
PHASE_RESUMES = 3
#: What lifts the mark of a holder that made no progress: finished work, or a wait that replaces it.
_NO_PROGRESS_LIFTS: tuple[Lift, ...] = ("pull_request", "wait")


class SessionEvent(NamedTuple):
    """The newest harness event of a task's session: the session record the session facts read."""

    event: str
    session: str
    at: float
    rebind: bool = False
    #: Which event of the task this is, so two events with the same time are two.
    seq: int = 0
    #: A settle the holder made while it waited on something of its own: the session works on, nothing is idle.
    waiting: bool = False
    #: When the host booted that ended the session, 0 for any other end: a boot's loss is no fault of the task's.
    boot: float = 0.0


class StartFailure(NamedTuple):
    """A start, resume or nudge the actor could not make, or a dispatch that never started: the task is parked with what
    happened and the question the operator answers."""

    reason: str
    what: str
    ask: str = DEFAULT_ASK
    options: tuple[str, ...] = DEFAULT_OPTIONS
    board_fault: bool = False
    visit: tuple[str, float] | None = None
    #: A session could not start: the park's ask is kept, and the holder at work lifts it.
    unstarted: bool = False
    #: What lifts the park's stuck mark with no operator answer.
    lifted_by: tuple[Lift, ...] = ("pull_request",)


class Dispatch(NamedTuple):
    """What a dispatch of `session` does to its task: `move` a Ready or answered task In, `pin` the session on a task that
    stays where it is (`rebind` when it is the same session under a new id), or `hold` a holder the task already has."""

    session: str
    kind: str
    answered: bool
    at: float


def unstarted_why(session: str, bound: float) -> str:
    return f"a dispatch of session {session} reported no start within {bound:.0f} s"


class TaskFacts(Protocol):
    """What a fact function reads and commands: the actor's adapter implements it over the live feed, store and probes."""

    @property
    def roles(self) -> Roles: ...
    @property
    def board_repo(self) -> str: ...

    def now(self) -> float: ...
    def sle(self, lane: str) -> Mapping[str, int]: ...
    def record(self, url: str) -> dict[str, Any] | None: ...
    def head_pushed_at(self, url: str) -> float: ...
    def citers(self, repo: str, number: int) -> Collection[str]: ...
    def delivered(self, name: str) -> Sequence[str]: ...
    def own_prs(self, agent: Agent) -> list[str]: ...
    def landed(self, record: dict[str, Any]) -> bool: ...
    def memory(self, name: str) -> Mapping[str, Any]: ...
    def request(self, agent: Agent) -> LaneRequest | None: ...
    def seed(self, agent: Agent) -> Mapping[str, Any] | None: ...
    def dependency_needs(self, name: str) -> Sequence[str]: ...
    def unfinished(self, name: str) -> tuple[str, ...]: ...
    def started(self, name: str) -> bool: ...
    def alive(self, name: str) -> bool | None: ...
    def owns_failure(self, name: str) -> bool: ...
    def settling(self, name: str) -> bool: ...
    def mid_turn(self, name: str) -> bool: ...
    def main_green(self) -> str | None: ...
    def is_open(self, name: str) -> bool: ...
    def is_done(self, name: str) -> bool: ...
    def is_archived(self, name: str) -> bool: ...
    def task(self, name: str) -> dict[str, Any] | None: ...
    def open_dependencies(self) -> list[dict[str, Any]]: ...
    @property
    def delivery_phase(self) -> str | None: ...
    def machine_task(self, phase: str, name: str) -> dict[str, Any] | None: ...

    def delivering(self, name: str) -> bool: ...
    def delivery_running(self, name: str) -> bool: ...

    def phases(self) -> list[str]: ...
    def sequence(self, agent: Agent) -> Sequence[str]: ...
    def waiting_on(self, agent: Agent) -> str | None: ...
    def heard(self, name: str) -> Sequence[str]: ...
    def session(self, name: str) -> SessionEvent | None: ...
    def holder(self, name: str) -> str: ...
    def restarting(self, agent: Agent) -> bool: ...
    def holds(self, name: str, session: str) -> bool: ...
    def holder_gone(self, name: str) -> bool: ...
    def idle_hooked(self) -> bool: ...
    def settle_answered(self, name: str) -> tuple[int, float]: ...
    def forget_nudges(self, name: str) -> None: ...
    def progress(self, agent: Agent) -> tuple[Any, ...]: ...
    def lost_answered(self, name: str) -> int: ...
    def hold_resume(self, name: str, awaited: dict[str, Any], unreachable: bool) -> None: ...
    def awake(self, name: str) -> bool: ...
    def awaiting(self, agent: Agent, lenses: bool = True) -> dict[str, Any] | None: ...
    def hold_await(self, name: str, awaited: dict[str, Any]) -> None: ...
    def busy(self, name: str) -> bool: ...
    def left_lane(self, name: str) -> str: ...
    def answer_spent(self, name: str, key: str) -> bool: ...
    def answered_since(self, name: str, at: float) -> bool: ...
    def ended_unproved(self, agent: Agent) -> bool | None: ...
    def nudge_key(self, agent: Agent) -> tuple[Any, ...]: ...
    def resumes(self, name: str, key: tuple[Any, ...]) -> int: ...
    def phase_resumes(self, agent: Agent) -> tuple[str, int]: ...
    def wait_ended(self, name: str) -> bool: ...
    def starting(self, name: str) -> bool: ...
    def refusal(self, name: str) -> str: ...
    def nudged_at(self, name: str) -> float | None: ...
    def fault_seen(self, agent: Agent) -> str: ...
    def journal(self, name: str, text: str, warning: bool = False) -> None: ...
    def start_failure(self, name: str) -> StartFailure | None: ...
    def deploy_event(self) -> str: ...

    def unsettled(self) -> None: ...
    def note_hold(self, agent: Agent, reasons: tuple[str, ...], prefix: str = HELD) -> None: ...
    def pin_held(self, name: str, on: bool) -> None: ...


def epoch(text: str) -> float | None:
    """Epoch seconds of an ISO date or timestamp (UTC when it names no zone); None when it is neither."""
    try:
        when = datetime.fromisoformat(text)
    except ValueError:
        return None
    return (when if when.tzinfo else when.replace(tzinfo=UTC)).timestamp()


def stamp(at: float) -> str:
    return datetime.fromtimestamp(at, UTC).strftime("%Y-%m-%d")


def need_of(need: str) -> tuple[str, int]:
    """`(task, criterion number)` of a dependency need `TASK-N#K`; a need that names no number is number 0, which
    no task has."""
    task, _, number = need.partition("#")
    return task, int(number) if number.isdigit() else 0


def cleared(facts: TaskFacts, dependency: str) -> bool:
    """Whether the dependency is done, or archived: its file left the lanes without reaching Done."""
    return facts.is_done(dependency) or facts.is_archived(dependency)


def missing(facts: TaskFacts, agent: Agent) -> tuple[str, ...]:
    """The dependencies the Board holds in no store: no open task, none done, none archived. Nothing finishes them."""
    return tuple(
        dependency
        for dependency in agent["dependencies"]
        if not facts.is_open(dependency) and not cleared(facts, dependency)
    )


def lost(facts: TaskFacts, agent: Agent) -> dict[str, str]:
    """The dependencies that can never finish, each with why: one the board holds in no store."""
    return {name: f"{name} is not on the board" for name in missing(facts, agent)}


def entered(agent: Agent) -> float:
    """When `agent` entered the Board lane it holds, as the feed's `entered` serves it."""
    return agent.get("entered") or 0.0


def proof_prs(facts: TaskFacts, agent: Agent) -> list[str]:
    """The pull requests whose ends prove a task's work. In Review, a task with no own pull request merged or open
    takes every cited one: another task's delivery may have superseded its own, which closed unmerged or never
    existed. An own pull request still open keeps a merged reference from standing for the task's delivery."""
    own = facts.own_prs(agent)
    if agent["state"] != facts.roles.review:
        return own
    if any((record := facts.record(url)) and record["state"] != "CLOSED" for url in own):
        return own
    return agent["prs"]


def latest_merge(facts: TaskFacts, agent: Agent) -> tuple[float, Mapping[str, Any]] | None:
    """The merge time and record of the latest of the pull requests that proved `agent`'s work."""
    merges = (
        (at, record)
        for url in proof_prs(facts, agent)
        if (record := facts.record(url))
        and record["state"] == "MERGED"
        and record["verdict"]["merged_at"]
        and (at := epoch(record["verdict"]["merged_at"])) is not None
    )
    return max(merges, key=lambda merge: merge[0], default=None)


def owed(agent: Agent) -> list[tuple[int, str]]:
    """The word criteria the task still owes before Review, each as its number and text: neither checked nor struck
    through, and not naming the render approval. The merge checks one that opens with it, before a Review or Needs
    attention task closes. An event or a sign-off meets its criterion later."""
    criteria = filter(worded, agent.get("criteria", ()))
    return [(n, text) for n, text in unresolved(criteria) if RENDER_APPROVAL not in text]


def pushed_back_at(agent: Agent) -> float:
    """When the newest pushback declared as needing a commit was written, 0.0 with none."""
    entries = agent.get("start_criteria") or ()
    return max((each.get("at", 0.0) for each in entries if each.get("needsCommit")), default=0.0)


def unpushed(facts: TaskFacts, agent: Agent) -> bool:
    """Whether no open pull request of the task has a head pushed since its newest pushback needing a commit: one new
    head answers it, whichever repository the fix is in. Push times are read only after such a pushback."""
    if not (pushback := pushed_back_at(agent)):
        return False
    opened = (url for url in facts.own_prs(agent) if (record := facts.record(url)) and record["state"] == "OPEN")
    return all(facts.head_pushed_at(url) < pushback for url in opened)


#: What an unready reason calls each checks verdict that holds a pull request back.
_UNREADY = {"pending": "pending", "failed": "failing", "passed": "passed"}


def why_unready(record: dict[str, Any], held: bool, stale: bool = False) -> list[str]:
    """The conditions that keep a pull request record from being ready: draft, conflicting, a conflict verdict still
    unknown, checks that are not passed, a criterion the task still owes, or a head not pushed since the pushback."""
    verdict = record["verdict"]
    return [
        reason
        for reason, holds in (
            ("draft", verdict["draft"]),
            ("conflicting", verdict["conflict"] == "conflicted"),
            ("mergeability not settled", verdict["conflict"] == "unknown"),
            (f"checks {_UNREADY[verdict['checks']]}", verdict["checks"] != "passed"),
            (OPEN_CRITERIA_HOLD, held),
            ("head not pushed since the pushback", stale),
        )
        if holds
    ]


def unready(facts: TaskFacts, agent: Agent) -> str | None:
    """Why each open pull request of the task's own delivery is not ready, else None."""
    held, stale = bool(owed(agent)), unpushed(facts, agent)
    parts = []
    for url in facts.own_prs(agent):
        record = facts.record(url)
        if record is not None and record["state"] == "OPEN" and (why := why_unready(record, held, stale)):
            parts.append(f"{record['repo']}#{record['number']} {', '.join(why)}")
    return "; ".join(parts) or None


def closed_lane(facts: TaskFacts, name: str, end_lanes: Collection[str]) -> str | None:
    """The lane `name` sits in when it is one where its holder's session ends once idle (`end_lanes`), else None. An
    archived task has no lean record, so the archive names its lane."""
    agent = facts.task(name)
    lane = agent["state"] if agent else facts.roles.final if facts.is_archived(name) else None
    return lane if lane in end_lanes else None


#: How long after the operator last wrote to a session it is kept, answered or not.
OPERATOR_WINDOW_S = 30 * 60


def session_kept(
    facts: TaskFacts,
    name: str,
    end_lanes: Collection[str],
    idle: bool,
    operator_at: float | None,
    now: float,
    parked_at: float | None = None,
) -> tuple[str, float | None]:
    """Why `name`'s session, `idle` or mid-turn and last written to by the operator at `operator_at`, is kept at `now`,
    and when the operator window keeping it ends; `("", None)` ends it. A session that parked its own task at
    `parked_at`, after the operator's last message, is not kept: the conversation the window protects is over."""
    if closed_lane(facts, name, end_lanes) is None:
        return "its lane does not close a session", None
    if (facts.task(name) or {}).get("frozen"):
        return "its session is halted by the task's freeze", None
    if not idle:
        return "its session is mid-turn", None
    if (
        operator_at is not None
        and (parked_at or 0.0) <= operator_at
        and (until := operator_at + OPERATOR_WINDOW_S) > now
    ):
        return f"the operator messaged it under {OPERATOR_WINDOW_S // 60} min ago", until
    return "", None


def pr_terminal(facts: TaskFacts, agent: Agent) -> tuple[str, str] | None:
    """The merge evidence when the task cites pull requests and every one has ended, else None. A check task that
    cites only other tasks' pull requests has no delivery of its own to wait for: its checked criteria close it.
    Review proves its work on `proof_prs`; every other lane still waits on its own pull requests only. In the
    working lane the latest merge must follow the task's work floor, unless `nothing_to_fix` holds."""
    own = facts.own_prs(agent)
    if not own and agent["prs"] and agent["type"] == "check":
        if not all(criterion["checked"] for criterion in agent.get("criteria", ())):
            return None
        proof = f"no pull request of its own; cites {', '.join(agent['prs'])}"
        return proof, f"{MERGE_EVIDENCE} {proof}"
    parts = []
    proved = proof_prs(facts, agent)
    for url in proved:
        record = facts.record(url)
        if record is None or record["state"] not in TERMINAL:
            return None
        if record["state"] == "MERGED" and not record["verdict"]["merged_at"]:
            return None  # merged on an event's word alone: the next read of GitHub settles it
        link = f"PR #{record['number']}" if record["repo"] == facts.board_repo else url
        if record["state"] == "MERGED" and not facts.landed(record):
            # merged into an integration branch not yet on main: the work is not delivered
            facts.note_hold(agent, (f"{link} merged into {record['verdict']['base']}, not main",), DONE_HELD)
            return None
        part = f"{record['repo']}#{record['number']} {record['state'].lower()}"
        if record["verdict"]["merge_commit"]:
            part += f" as {record['verdict']['merge_commit']}"
        parts.append(f"{part} ({link})")
    if not parts:
        return None
    merge = latest_merge(facts, agent)
    if before_work_floor(facts, agent, merge[0] if merge else None):
        return None  # the merge predates the work floor: a reopened task's earlier delivery proves nothing
    # the board's guard wants the evidence to name every cited pull request: a reference is named as one, not proof
    if references := [url for url in agent["prs"] if url not in proved]:
        parts.append(f"cites as a reference, not proof: {', '.join(references)}")
    proof = "; ".join(parts)
    return proof, f"{MERGE_EVIDENCE} {proof}"


def nothing_to_fix(facts: TaskFacts, agent: Agent) -> bool:
    """Whether a reopened task's earlier merge is the delivery again: a green seed cleared the red seed that reopened it
    (`seed_cleared`), or the holder's session settles on a final summary recorded since the task entered the working
    lane, the holder finding nothing to fix. The merge alone is no proof, and the holder's summary alone none while it
    may still be at work."""
    if seed_cleared(facts, agent):
        return True
    summary = (agent.get("final_summary") or "").strip()
    return facts.settling(agent["id"]) and summary not in ("", facts.memory(agent["id"]).get("floor_summary") or "")


def seed_cleared(facts: TaskFacts, agent: Agent) -> bool:
    """Whether the red seed that reopened the task has a clear after it: a later green seed run contains the red commit,
    so the failing tests pass on main."""
    seed = facts.seed(agent)
    return seed is not None and seed["cleared"] is not None


def work_floor(facts: TaskFacts, agent: Agent) -> float:
    """When the working lane's shipped work stops counting: the task's last entry other than an answer out of Needs
    attention, kept in memory on each entry. A task with none counts every merge: the feed's newest event time is no
    entry."""
    return facts.memory(agent["id"]).get("work_floor") or 0.0


def before_work_floor(facts: TaskFacts, agent: Agent, merged: float | None) -> bool:
    """Whether a merge at `merged` is a reopened working task's earlier delivery: it predates the work floor and the
    holder found something left to do."""
    return (
        agent["state"] == facts.roles.working
        and merged is not None
        and merged < work_floor(facts, agent)
        and not nothing_to_fix(facts, agent)
    )


def holder_at_work(facts: TaskFacts, name: str) -> bool:
    """Whether `name`'s live holder is still working, as it may yet deliver another change: its turn is open, its last
    settle waits on background work of its own, or a delivery run has not finished."""
    if facts.holder_gone(name):
        return False
    if facts.mid_turn(name):
        return True
    last_session_event = facts.session(name)
    if last_session_event is None or last_session_event.event in (SESSION_ENDED, SESSION_REPLACED):
        return False
    in_background = last_session_event.event == SESSION_SETTLED and last_session_event.waiting
    return in_background or facts.delivery_running(name)


def pr_merged(facts: TaskFacts, agent: Agent) -> tuple[str, str] | None:
    """The merge evidence when every pull request the task cites has ended and at least one merged, else None: a
    delivery closed unmerged is no proof of the work. A closed one beside a merged one stays cited for the audit
    trail and is named closed in the evidence, which the board's proof guard asks to name every cited one. A Needs
    attention task with work unfinished stays asked: its merge closes it only once nothing is left. No merge closes a
    task while `holder_at_work`."""
    terminal = pr_terminal(facts, agent)
    records = [facts.record(url) for url in proof_prs(facts, agent)]
    merged = any(record and record["state"] == "MERGED" for record in records)
    if not (terminal and merged) or (agent["state"] == facts.roles.attention and facts.unfinished(agent["id"])):
        return None
    return None if holder_at_work(facts, agent["id"]) else terminal


def closed_unmerged(facts: TaskFacts, agent: Agent) -> tuple[str, OperatorAsk] | None:
    """The closed pull requests and the question when every pull request the task cites has ended and none merged:
    its delivery is gone, and the operator picks a redelivery or the archive."""
    terminal = pr_terminal(facts, agent)
    records = [facts.record(url) for url in proof_prs(facts, agent)]
    if not terminal or any(not record or record["state"] != "CLOSED" for record in records):
        return None
    return terminal[0], attention_ask(
        f"Every pull request the task cites closed unmerged: {', '.join(proof_prs(facts, agent))}",
        "its delivery is gone",
        ("redeliver it on a new pull request", "archive the task"),
        "Redeliver or archive?",
    )


def superseded(facts: TaskFacts, agent: Agent) -> bool:
    """Whether each of the task's own pull requests has a successor: a later one in the same repository, on main,
    delivered by a task this one depends on or one citing the closed one, whatever lane or archive it has reached."""
    urls = facts.own_prs(agent)
    for url in urls:
        if not (closed := facts.record(url)):
            return False
        linked = {*agent["dependencies"], *facts.citers(closed["repo"], closed["number"])} - {agent["id"]}
        if not any(
            (record := facts.record(delivered))
            and record["state"] == "MERGED"
            and record["repo"] == closed["repo"]
            and record["number"] > closed["number"]
            and facts.landed(record)
            for name in linked
            for delivered in facts.delivered(name)
        ):
            return False
    return bool(urls)


def pr_closed_unmerged(facts: TaskFacts, agent: Agent) -> tuple[str, OperatorAsk] | None:
    """`closed_unmerged`, the operator's ask, unless the task's pull requests were `superseded` outside Review: it
    then keeps its lane and moves on its dependencies and open criteria."""
    closed = closed_unmerged(facts, agent)
    if closed is None or (agent["state"] != facts.roles.review and superseded(facts, agent)):
        return None
    return closed


def answer_to(agent: Agent, ask: OperatorAsk) -> dict[str, Any] | None:
    """The operator's answer to `ask`, else None."""
    return start_criteria.answer_of(agent["start_criteria"], ask)


def asked_as(agent: Agent, reason: str) -> list[dict[str, Any]]:
    """The `operator_answer` criteria whose ask displays as `reason`: a park's request outlives the stored ask, which a
    later park drops. One written before the ask was stored typed holds that paragraph itself."""
    words = " ".join(reason.split())
    return [
        each
        for each in agent["start_criteria"]
        if each["kind"] == start_criteria.OPERATOR_ANSWER
        and " ".join((render(ask) if isinstance(ask := each.get("ask"), dict) else ask or "").split()) == words
    ]


def pr_closed_unmerged_complete(facts: TaskFacts, agent: Agent) -> tuple[str, str] | None:
    """The closed pull requests and the statement when `closed_unmerged` holds and every criterion is checked or struck
    and a final summary is recorded: the work needed no merge, so nothing is left to ask. An operator's answer after the last ask
    outranks the summary, and is the statement once the task's session settles: a session that ended its turn on it
    redelivered nothing. A checked task with none of these is a rejected change: `pr_closed_unmerged` asks about it unless
    `superseded`."""
    if (closed := closed_unmerged(facts, agent)) is None:
        return None
    ticks = tuple(resolved(criterion) for criterion in agent.get("criteria", ()))
    if not ticks or not all(ticks):
        return None
    if (answer := answer_to(agent, closed[1])) is None:
        statement = (agent.get("final_summary") or "").strip() or None
    # an archive answer archives; a redeliver or wait answer keeps the task open
    elif facts.settling(agent["id"]) and answer["choice"] == "other":
        statement = answer["words"]
    else:
        statement = None
    if statement is None:
        return None
    return closed[
        0
    ], f"Every pull request it cites closed unmerged, every criterion is checked: {closed[0]}. {statement}"


def pr_merged_unfinished(facts: TaskFacts, agent: Agent) -> tuple[Any, OperatorAsk] | None:
    """The merge evidence and what is left when the task's pull requests merged and the board reports work
    unfinished, else None, as the ask. A read that fails reports its
    error: the task is asked about, never closed."""
    merged = pr_merged(facts, agent)
    if merged is None or not (left := facts.unfinished(agent["id"])):
        return None
    proof, comment = merged
    return (proof, left), attention_ask(
        f"{comment} Unfinished: {'; '.join(left)}",
        "its pull request merged with work left",
        ("deliver the rest in a new session", "rescope the task"),
        "Which?",
    )


def _delivery_begun(facts: TaskFacts, name: str) -> bool:
    placed = facts.machine_task(facts.delivery_phase or "", name) or {}
    # only a delivery run ships: a check run on its own moves the row too. The trail keeps this step past its cap
    return any(step["event"] == "DELIVER_STARTED" for step in placed.get("trail") or ())


def criteria_checked(facts: TaskFacts, agent: Agent, *, ending: bool = False) -> tuple[int, str] | None:
    """The criteria count when every criterion is checked or struck and the task ships no pull request: its phase
    sequence has no `deliver`, or its delivery never began (no change to ship) and its holder's session settled (or is
    `ending` its turn), or ended in Needs attention. A settle closes nothing while the task asks the operator (`operator_asked`).
    A delivering task with criteria otherwise never closes here: its pull request or an archive does. A delivered
    pull request that has not ended holds it either way, except an open draft a no-`deliver` task cites, handed to a follow-up task. A task with no criteria (an audit signal) always needs that final summary and no pull request.
    A task citing none whose board reports work unfinished (a pushed branch the forge reports with commits not on the default branch) is held from Done
    under `DONE_HELD`."""
    ticks = [resolved(criterion) for criterion in agent.get("criteria", ())]
    if not all(ticks):
        return None
    ships_pr = facts.delivery_phase in facts.sequence(agent)
    if any(
        (record := facts.record(url)) is None
        or (record["state"] not in TERMINAL and (ships_pr or not record["verdict"]["draft"]))
        for url in facts.own_prs(agent)
    ):
        # a pull request it cites that has not ended is not shipped nothing; a no-deliver task's open draft is a
        # handed-off one a follow-up task delivers
        return None
    summary = (agent.get("final_summary") or "").strip()
    if not ticks and (facts.own_prs(agent) or not summary):
        return None
    if all(map(struck, agent.get("criteria", ()))) and summary == facts.memory(agent["id"]).get("reopen_summary"):
        return None  # no criterion proves this task, and its summary is the one it closed on before the reopen
    if not facts.own_prs(agent) and (left := facts.unfinished(agent["id"])):
        facts.note_hold(agent, tuple(left), DONE_HELD)  # an undelivered change is delivered first, never closed
        return None
    if ships_pr and ticks:
        # a final summary can precede the push: only a settled or ended session that never began its delivery shipped nothing
        if _delivery_begun(facts, agent["id"]) or not (agent.get("final_summary") or "").strip():
            return None
        parked = agent["state"] == facts.roles.attention
        settled = (ending or facts.settling(agent["id"])) and not operator_asked(facts, agent)
        if not (settled or (parked and (not facts.holder(agent["id"]) or facts.holder_gone(agent["id"])))):
            return None
    shown = f"Every criterion is checked ({len(ticks)})" if ticks else "The task has no criteria"
    return len(ticks), f"{shown} and the task ships no pull request."


def question(agent: Agent) -> str:
    """The question a task's stored ask puts to the operator, empty with none."""
    return render(ask) if (ask := agent.get("ask")) else ""


def lifted_by(agent: Agent) -> Collection[str]:
    """What lifts the task's stuck mark, empty for a task with none."""
    return (agent.get("stuck") or {}).get("lifted_by", ())


def no_progress_ask(agent: Agent) -> bool:
    """Whether the task is stuck on a holder that made no progress: a wait or a no-PR close replaces its ask with no
    operator answer, as neither replaces an ask a session or the operator raised."""
    return "wait" in lifted_by(agent)


def cleared_merge(facts: TaskFacts, agent: Agent) -> bool:
    """Whether a Needs attention task holds only the actor's own no-progress ask while a green seed cleared the red seed
    that reopened it (`seed_cleared`): the merge it was reopened from closes it, and the ask gives way as a wait's does."""
    return agent["state"] == facts.roles.attention and no_progress_ask(agent) and seed_cleared(facts, agent)


def unanswered(agent: Agent) -> OperatorAsk | None:
    """The task's stored ask while the operator has not answered it, else None."""
    return ask if (ask := agent.get("ask")) and answer_to(agent, ask) is None else None


def asking(facts: TaskFacts, agent: Agent) -> OperatorAsk | None:
    """The unanswered ask a task outside Needs attention owes the operator once its holder's turn ends: the one its
    pending ask request holds, else None."""
    if not (ask := unanswered(agent)):
        return None
    request = facts.request(agent)
    return ask if request is not None and request.kind == "ask" else None


def operator_asked(facts: TaskFacts, agent: Agent) -> bool:
    """Whether the task puts the operator an ask that finished work does not settle: its stored ask in Needs attention,
    elsewhere the one it owes at its holder's turn end (`asking`). A stuck mark a ready pull request lifts is none."""
    ask = agent.get("ask") if agent["state"] == facts.roles.attention else asking(facts, agent)
    return bool(ask) and "pull_request" not in lifted_by(agent)


def pr_ready(facts: TaskFacts, agent: Agent) -> tuple[str, str] | None:
    """The ready or merged pull requests when the task cites one and no open one of them is unready, else None; a
    closed pull request is no delivery and holds nothing. A task with a criterion it still owes
    (`owed`) stays put until it is checked or struck through. After a pushback needing a commit, an open pull request is ready only on a
    head pushed after it: work checked but never pushed is not on it. An open pull request is ready only when its conflict verdict is not conflicted
    and its checks verdict is passed: a required check not posted is not green,
    a push re-arms the gate, and a repository whose ruleset requires none rolls up passed as soon as the pull
    request is not a draft. A delivery run not yet finished, or a commit it never pushed, holds the task: green checks can
    be an older head's. A task in Needs attention whose stored ask stays there, answered or not (the
    answer's resume moves it to In Progress, and a bounce to Review would race it),
    unless a ready pull request lifts its stuck mark (`operator_asked`)."""
    if operator_asked(facts, agent):
        return None
    parts = []
    held, stale = bool(owed(agent)), unpushed(facts, agent)
    # In the working lane a PR merged before the work floor is shipped work (a post-merge send back).
    floor = work_floor(facts, agent) if agent["state"] == facts.roles.working else 0.0
    for url in facts.own_prs(agent):
        record = facts.record(url)
        if record is None:
            continue
        merged = record["state"] == "MERGED" and record["verdict"]["merged_at"]
        if merged and (epoch(record["verdict"]["merged_at"]) or 0.0) < floor:
            continue
        if merged:
            parts.append(f"{record['repo']}#{record['number']} merged")
        elif record["state"] == "OPEN":
            if why_unready(record, held, stale):
                return None  # Review waits for the last open pull request to go green
            parts.append(f"{record['repo']}#{record['number']} ready")
    if not parts or facts.delivering(agent["id"]):
        return None
    proof = "; ".join(parts)
    return proof, f"Pull request ready: {proof}"


def open_pulls(
    facts: TaskFacts, agent: Agent, said: str, problem: Callable[[dict[str, Any]], bool]
) -> tuple[str, str] | None:
    """The open pull requests of the task's own delivery that `problem` holds of, with the comment `said` names them
    in, else None. The head commit is in the evidence, so a push that fails or conflicts again is a new fact."""
    parts = []
    for url in facts.own_prs(agent):
        record = facts.record(url)
        if record is not None and record["state"] == "OPEN" and problem(record):
            parts.append(f"{record['repo']}#{record['number']} at {record['verdict']['head'][:12]}")
    if not parts:
        return None
    proof = "; ".join(parts)
    return proof, f"{said}: {proof}."


def pr_checks_failed(facts: TaskFacts, agent: Agent) -> tuple[str, str] | None:
    """The open pull requests whose required checks failed, else None."""
    return open_pulls(
        facts,
        agent,
        "Pull request checks failed",
        lambda record: record["verdict"]["checks"] == "failed",
    )


def pr_failing(facts: TaskFacts, agent: Agent) -> tuple[str, OperatorAsk] | None:
    """The open pull requests whose required checks failed, with the ask that says so, else None."""
    failing = pr_checks_failed(facts, agent)
    return failing and (
        failing[0],
        attention_ask(
            failing[1],
            "its required checks fail on the pull request head",
            ("fix it on the task branch and redeliver", "rescope the task"),
            ATTENTION_QUESTION,
        ),
    )


def pr_draft(facts: TaskFacts, agent: Agent) -> tuple[str, str] | None:
    """The open pull requests that are drafts, else None."""
    return open_pulls(facts, agent, "Pull request is a draft", lambda record: record["verdict"]["draft"])


def _conflicts(record: dict[str, Any]) -> bool:
    return record["verdict"]["conflict"] == "conflicted"


def pr_conflicting(facts: TaskFacts, agent: Agent) -> tuple[str, str] | None:
    """The open pull requests that conflict with their base, else None."""
    return open_pulls(facts, agent, "Pull request conflicts with its base", _conflicts)


def rebase_target(facts: TaskFacts, agent: Agent) -> str:
    """The remote branch each conflicting open pull request of the task needs rebased on: its own base, not always main."""
    records = (facts.record(url) for url in facts.own_prs(agent))
    bases = sorted({r["verdict"]["base"] for r in records if r is not None and r["state"] == "OPEN" and _conflicts(r)})
    return " and ".join(f"origin/{base}" for base in bases)


def phase_resumed(facts: TaskFacts, agent: Agent) -> Held:
    """The time and comment of the newest step of a phase in `[sequences]` the task's session took after the task
    entered its lane: the session going back to work is the event that sends the task back."""
    if review_unchanged(facts, agent):
        return None
    since = entered(agent)
    merged = delivery_merged(facts, agent)
    steps = [
        (at, phase)
        for phase in facts.phases()
        if (placed := facts.machine_task(phase, agent["id"]))
        and (at := resumed_at(phase, placed, since, facts.delivery_phase, merged)) is not None
    ]
    if not steps:
        return None
    at, phase = max(steps)
    return at, f"Its session resumed the {phase} phase. Sent back to In Progress."


def review_unchanged(facts: TaskFacts, agent: Agent) -> bool:
    """Whether every own pull request is open, at the head the task entered Review with and ready but for a conflict: a
    session resuming a phase on it changes nothing a reviewer sees, so it stays in Review until a push gives it a new
    head. A conflict alone is left to the installation's policy."""
    seen = facts.memory(agent["id"]).get("reviewed") or {}
    urls = facts.own_prs(agent)
    held, stale = bool(owed(agent)), unpushed(facts, agent)
    return bool(urls) and all(
        (record := facts.record(url))
        and record["state"] == "OPEN"
        and seen.get(url) == record["verdict"]["head"]
        and set(why_unready(record, held, stale)) <= {"conflicting"}
        for url in urls
    )


def delivery_merged(facts: TaskFacts, agent: Agent) -> bool:
    """Whether every own pull request has ended and at least one merged."""
    states = _own_pull_states(facts, agent) or set()
    return "MERGED" in states and states <= set(TERMINAL)


def resumed_at(phase: str, placed: dict[str, Any], entered: float, delivery: str | None, merged: bool) -> float | None:
    # A delivery run that began before the task entered its lane is the holder finishing the run that put it there,
    # so its steps never count: a run ends with its `DELIVER_FINISHED`, and only one that begins after `entered` is
    # work resuming. Once merged, a step outside a started run is a leftover, as is the docs check the lint publishes
    # to the other phases too.
    if phase != delivery:
        if merged:
            work = (step["at"] for step in placed["trail"] if step["event"] != "DOCS_RECONCILED")
            return max((at for at in work if at > entered), default=None)
        return placed["active"] if placed["active"] > entered else None
    began: float | None = None
    newest = None
    for step in placed["trail"]:
        if began is None and (not merged or step["event"] == "DELIVER_STARTED"):
            began = step["at"]
        if began is not None and began > entered:
            newest = step["at"]
        if step["event"] == "DELIVER_FINISHED":
            began = None
    return newest


def operator_pushback(facts: TaskFacts, agent: Agent) -> tuple[str, str] | None:
    """The criteria a Review task still owes, which an operator's pushback adds: the move they cause sends them back to
    the holder, whose session they wake. Checking or striking one through is the reply."""
    if not (open_ := owed(agent)):
        return None
    listed = "; ".join(f"#{n} {text}" for n, text in open_)
    return listed, f"Sent back: open criteria {listed}"


def _requested(kind: str) -> Callable[[TaskFacts, Agent], Held]:
    """The fact that the task's pending request is of `kind`: the request's version, and its words, the comment a move
    makes."""

    def requested(facts: TaskFacts, agent: Agent) -> Held:
        request = facts.request(agent)
        return (f"{kind}:{request.version}", request.reason) if request is not None and request.kind == kind else None

    return requested


wait_requested = _requested("wait")
ask_requested = _requested("ask")
_archive_comment = _requested("archive")


def _own_pull_states(facts: TaskFacts, agent: Agent) -> set[str] | None:
    """The states of the task's own pull requests, None while any has no record: an unread one may be open or merged."""
    records = [facts.record(url) for url in facts.own_prs(agent)]
    return None if not all(records) else {record["state"] for record in records if record}


def archive_dropped(facts: TaskFacts, agent: Agent) -> str | None:
    """The comment that answers the task's pending archive request when an own pull request merged: the request
    abandons work that landed, so it is never carried out and its requester is told."""
    if _archive_comment(facts, agent) is None or "MERGED" not in (_own_pull_states(facts, agent) or ()):
        return None
    return f"{ARCHIVE_DROPPED} a pull request of the task merged, so it is not abandoned"


def landed_refused(facts: TaskFacts, agent: Agent) -> str | None:
    """The comment that answers the task's pending landed-elsewhere request when the pull request it names closes
    nothing: the request is left as it was, the task In Progress, and its holder is told why."""
    if (asked := facts.request(agent)) is None or asked.kind != "landed":
        return None
    own = facts.own_prs(agent)
    if (record := facts.record(asked.reason)) is None:
        why = "the board holds no record of it"
    elif asked.reason in own:
        why = "it is the task's own pull request"
    elif record["state"] != "MERGED" or not record["verdict"]["merged_at"]:
        why = "it has not merged"
    elif not facts.landed(record):
        why = f"it merged into {record['verdict']['base']}, not the default branch"
    elif (states := _own_pull_states(facts, agent)) is None or "OPEN" in states:
        why = "the task's own pull request may be open or unread"
    elif unresolved(agent.get("criteria", ())):
        why = "a criterion is open"
    else:
        return None
    return f"{LANDED_REFUSED} {asked.reason} lands nothing: {why}."


def landed_requested(facts: TaskFacts, agent: Agent) -> Held:
    """The merge evidence when the task's pending landed-elsewhere request names a pull request merged on the default
    branch that is none of the task's own, and every criterion is checked or struck: another task's merge landed this fix."""
    if landed_refused(facts, agent) is not None or (asked := facts.request(agent)) is None or asked.kind != "landed":
        return None
    record = facts.record(asked.reason) or {}
    return f"landed:{asked.version}", (
        f"{MERGE_EVIDENCE} {asked.reason} landed the fix: {record['repo']}#{record['number']} merged as "
        f"{record['verdict']['merge_commit']}, and every criterion is checked."
    )


def close_requested(facts: TaskFacts, agent: Agent) -> Held:
    """The task's pending reasoned close, and the comment that records its reason and requester."""
    if (asked := facts.request(agent)) is None or asked.kind != "close":
        return None
    return f"close:{asked.version}", close_comment(asked.reason, asked.by)


def archive_requested(facts: TaskFacts, agent: Agent) -> Held:
    """The task's pending archive request, else, once its holder's turn ends, the recorded answer that chose archive,
    to any ask, so the choice archives whether or not the session wrote the request. An open own pull request does not hold it: the `archived`
    hook closes the pull request. A merged one drops it (`archive_dropped`)."""
    if held := _archive_comment(facts, agent):
        if (states := _own_pull_states(facts, agent)) is None:
            facts.unsettled()
            return None
        return None if "MERGED" in states else held
    if facts.mid_turn(agent["id"]):
        return None  # the holder's turn may still redeliver: its settle derives the task again
    answer = start_criteria.answer_of(agent["start_criteria"])
    return (f"archive:{answer['evidence']}", answer["evidence"]) if answer and answer["choice"] == "archive" else None


freeze_requested = _requested("freeze")
unfreeze_requested = _requested("unfreeze")


def requested_lane(facts: TaskFacts, agent: Agent) -> str:
    """The lane the task's pending move request names."""
    request = facts.request(agent)
    return request.lane if request is not None else ""


def move_requested(facts: TaskFacts, agent: Agent) -> Held:
    """The pending move request: the request, and the words it gives, which the move records (only the operator's gives
    none, so such a move is recorded as made at the operator's request)."""
    held = _requested("move")(facts, agent)
    if held is None:
        return None
    return held[0], held[1] or f"Moved to {requested_lane(facts, agent)} at the operator's request."


def deps_done(facts: TaskFacts, agent: Agent) -> Held:
    """The dependencies once every one is done and merged, an empty tuple when the task has none, and no Start
    Criteria gate it."""
    dependencies = tuple(agent["dependencies"])
    facts.pin_held(agent["id"], False)
    if unmet(facts, agent) or start_criteria.waits(agent["start_criteria"]) or _pinned(facts, agent):
        return None
    comment = "Every dependency has merged."
    if ahead := early(facts, agent):
        comment = f"Stale dependency {', '.join(ahead)}: it stays open for criteria this task does not need. {comment}"
    return dependencies, comment


def _pinned(facts: TaskFacts, agent: Agent) -> bool:
    if waiting := facts.waiting_on(agent):
        facts.pin_held(agent["id"], True)
        facts.note_hold(agent, (waiting,))
    return bool(waiting)


def deps_done_with_pr(facts: TaskFacts, agent: Agent) -> Held:
    """`deps_done` for a task that cites a ready or merged pull request, which a state returns to Review rather than Ready.

    A started task parked out of Review or Needs attention resumes In Progress instead (`deps_done`): its park
    asked for more work, so the pull request it cites is no reason to review it again."""
    if facts.started(agent["id"]) and facts.memory(agent["id"]).get("parked_out"):
        return None
    return deps_done(facts, agent) if pr_ready(facts, agent) else None


def answer_key(agent: Agent) -> str | None:
    """What identifies the answer a Needs attention task carries: the evidence of its met `operator_answer` criterion;
    None with no answer, as for a Done task the feed publishes as a dot, which carries no criteria."""
    answer = start_criteria.answer_of(agent.get("start_criteria") or [])
    return None if answer is None else answer.get("evidence") or ""


def answer_session(agent: Agent) -> str:
    """The session whose turn the task's answer cites, empty with no answer or one recorded before sessions were kept."""
    answer = start_criteria.answer_of(agent["start_criteria"])
    return "" if answer is None else answer.get("session") or ""


def answer_recorded(facts: TaskFacts, agent: Agent) -> Held:
    """The answer a Needs attention task carries (`answer_key`), which a follow-up ask replaces. An answer the task
    already left the lane with moves nothing again, though a met criterion outlives the move. A `wait` answer never
    resumes: an open dependency, milestone or event wait parks the task (`deps_unresolved`), else it stays."""
    section = answer_key(agent)
    if section is None or _chose_wait(agent) or facts.memory(agent["id"]).get("spent_answer") == section:
        return None
    return section, f"{ANSWERED_NOTE} the question carries an answer."


def _chose_wait(agent: Agent) -> bool:
    return (start_criteria.answer_of(agent.get("start_criteria") or []) or {}).get("choice") == "wait"


def deps_done_unasked(facts: TaskFacts, agent: Agent) -> Held:
    """`deps_done` for a Needs attention task with dependencies and no question pending, once one reached Done after the
    task entered the lane: one already Done then, as on an operator's move there, never held it."""
    if not agent["dependencies"] or question(agent):
        return None
    since = entered(agent)
    if not any((dep := facts.task(name)) and entered(dep) > since for name in agent["dependencies"]):
        return None
    return deps_done(facts, agent)


def deps_done_asked(facts: TaskFacts, agent: Agent) -> Held:
    """`deps_done` for a Waiting task that kept its question when it parked on a board fix: the fix finished, so the
    question goes back to the operator."""
    return deps_done(facts, agent) if question(agent) else None


def deadline(facts: TaskFacts, agent: Agent) -> tuple[float, str] | None:
    """When the task's service level expectation ends, in epoch seconds, and what it is counted from: the latest
    `expect_by` plus the lane's grace days. None when the task declares no date, is exempt (gated only on dependencies,
    each still In Progress or Review) or has no entry time."""
    if not entered(agent):
        return None
    if not start_criteria.waits(agent["start_criteria"]) and moving(facts, agent):
        return None
    dates = [stamp for stamp in map(epoch, start_criteria.expect_dates(agent["start_criteria"])) if stamp]
    sle = facts.sle(agent["state"])
    if not dates:
        return None
    return max(dates) + sle["grace_days"] * DAY_S, f"expect_by {stamp(max(dates))} plus {sle['grace_days']} days"


def moving(facts: TaskFacts, agent: Agent) -> bool:
    """Whether the task has open dependencies and each is In Progress or Review: work is under way on its gate."""
    roles = facts.roles
    open_ = [dependency for dependency in agent["dependencies"] if not cleared(facts, dependency)]
    return bool(open_) and all(
        (facts.task(dependency) or {}).get("state") in (roles.working, roles.review) for dependency in open_
    )


def overdue(facts: TaskFacts, agent: Agent) -> Held:
    """The deadline and the ask naming what gates the task, when it is past its service level
    expectation; None when nothing gates it, as `deps_done` releases it."""
    due = deadline(facts, agent)
    now = facts.now()
    if not due or due[0] > now:
        return None
    gate = [*unmet(facts, agent), *(each["id"] for each in start_criteria.waits(agent["start_criteria"]))]
    if not gate:
        if not (pinned := facts.waiting_on(agent)):
            return None
        gate = [pinned]
    days = int((now - entered(agent)) // DAY_S)
    return due[0], attention_ask(
        f"Waiting {days} days, past its service level expectation ({due[1]})",
        f"it is still gated on {', '.join(gate)}",
        ("release it", "re-park it on a new wait", "close it"),
        "Release it, re-park it on a new wait, or close it?",
    )


def criteria_met(facts: TaskFacts, agent: Agent) -> Held:
    """The subjects heard, once every wait has cleared: each event and milestone one, and each dependency. An event can
    be heard for a wait an edit has just dropped, before the actor indexes the edit."""
    heard = set(facts.heard(agent["id"]))
    waits = start_criteria.open_waits(agent["start_criteria"])
    if not waits or not all(heard.intersection(each) for each in waits):
        return None
    if unmet(facts, agent) or _pinned(facts, agent):
        return None
    arrived = sorted(heard.intersection(subject for each in waits for subject in each))
    return tuple(arrived), f"Event {', '.join(arrived)} arrived."


def deps_unresolved(facts: TaskFacts, agent: Agent) -> Held:
    """The dependencies that are not done, when there are any, else what an answered `wait` waits on
    (`_answered_waits`). A task `pr_closed_unmerged` asks about is held by that ask instead until an answer to it keeps
    the task open: waiting on a dependency would move it back out of Needs attention, or out of reach of the settle
    that archives or closes it."""
    open_ = unmet(facts, agent) or _answered_waits(facts, agent)
    if not open_ or ((closed := pr_closed_unmerged(facts, agent)) and not _keeps_open(agent, closed[1])):
        return None
    return open_, f"Not done: {', '.join(open_)}."


def _answered_waits(facts: TaskFacts, agent: Agent) -> tuple[str, ...]:
    if agent["state"] != facts.roles.attention or not _chose_wait(agent):
        return ()
    if facts.memory(agent["id"]).get("spent_answer") == answer_key(agent):
        return ()  # the task already left the lane with this answer
    return tuple(each["subject"] for each in start_criteria.waits(agent["start_criteria"]) if each["subject"])


def _keeps_open(agent: Agent, ask: OperatorAsk) -> bool:
    """Whether an answer to the closed-unmerged `ask` leaves work to do: not an archive, and not an answer of another kind
    on a task with every criterion checked, which closes it."""
    if not (answer := answer_to(agent, ask)) or answer["choice"] == "archive":
        return False
    ticks = tuple(resolved(criterion) for criterion in agent.get("criteria", ()))
    return answer["choice"] != "other" or not ticks or not all(ticks)


def owner_stale(facts: TaskFacts, agent: Agent) -> tuple[str, str] | None:
    """The green main SHA and the closing note when the task owns a failure (`owner_source`), main's Validate passed,
    and no open task lists it as a dependency; a red main names no signature, so it closes nothing."""
    if not facts.owns_failure(agent["id"]):
        return None
    waited_on = any(
        agent["id"] in (name.split("#")[0] for name in each["dependencies"]) for each in facts.open_dependencies()
    )
    sha = None if waited_on else facts.main_green()
    if not sha:
        return None
    return sha, f"Closed: main's Validate passed at {sha} and no open task waits on this failure."


def unmet(facts: TaskFacts, agent: Agent) -> tuple[str, ...]:
    """The dependencies that are neither done nor early: still open for what the task waits on."""
    ahead = early(facts, agent)
    return tuple(
        dependency
        for dependency in agent["dependencies"]
        if not cleared(facts, dependency) and dependency not in ahead and not owner_green(facts, dependency)
    )


def owner_green(facts: TaskFacts, dependency: str) -> bool:
    """Whether the dependency owns a failure (`owner_source`) and main's Validate passed: the failure no longer holds
    a task waiting on it, whatever lane the owner is in."""
    return facts.owns_failure(dependency) and bool(facts.main_green())


def early(facts: TaskFacts, agent: Agent, needs: Sequence[str] | None = None) -> tuple[str, ...]:
    """The open dependencies whose every criterion the task's record says it needs (`dependencyNeeds`, `TASK-N#K`)
    is checked: the fact the task waited on holds, whatever the dependency still has open. A dependency with no
    need names the whole task; a record the board cannot read names none. `needs` is a read the caller already holds."""
    open_ = [dependency for dependency in agent["dependencies"] if not cleared(facts, dependency)]
    if not open_:
        return ()
    needs = facts.dependency_needs(agent["id"]) if needs is None else needs
    wanted: dict[str, list[int]] = {}
    for task, number in map(need_of, needs):
        wanted.setdefault(task, []).append(number)
    return tuple(
        dependency for dependency in open_ if dependency in wanted and checked(facts, dependency, wanted[dependency])
    )


def checked(facts: TaskFacts, dependency: str, numbers: list[int]) -> bool:
    """Whether `dependency` has every criterion `numbers` names, each checked."""
    ticks = {criterion["n"]: criterion["checked"] for criterion in (facts.task(dependency) or {}).get("criteria", ())}
    return all(ticks.get(number, False) for number in numbers)


def stale(facts: TaskFacts, agent: Agent) -> dict[str, list[str]]:
    """The record changes that drop the early dependencies and their needs, none when there are none."""
    needs = facts.dependency_needs(agent["id"])
    if not (ahead := early(facts, agent, needs)):
        return {}
    return {
        "dependencies": [dependency for dependency in agent["dependencies"] if dependency not in ahead],
        "dependencyNeeds": [need for need in needs if need_of(need)[0] not in ahead],
    }


def ended_session(facts: TaskFacts, agent: Agent) -> Held:
    """The harness ended the session the task names as its holder: the evidence is the end's own time, so one end is
    carried out once."""
    seen = facts.session(agent["id"])
    if seen is None or seen.event not in (SESSION_ENDED, SESSION_REPLACED):
        return None
    if not facts.holds(agent["id"], seen.session):
        return None
    return seen.at, ""


def _holding(facts: TaskFacts, name: str, session: str) -> str:
    holder = facts.holder(name)
    # an ended holder keeps the task until a session takes it, `session` here
    return "" if holder and holder != session and facts.holder_gone(name) else holder


def undispatched(facts: TaskFacts, agent: Agent, session: str, rebind: bool) -> str:
    """Why a dispatch of `session` leaves it without the task, empty when the task is its to take."""
    name, roles, state = agent["id"], facts.roles, agent["state"]
    if state not in (roles.ready, roles.attention, roles.working, roles.review):
        return f"{name}: the dispatch was not acted on: state {state}"
    if state == roles.review and not rebind:
        return f"{name} is in {roles.review}: only a resume is dispatched to it"
    holder = _holding(facts, name, session)
    if holder and not facts.holds(name, session):
        return f"{name} is held by {holder}"
    unstarted = facts.memory(name).get("unstarted") == session
    if state == roles.attention and not rebind and unstarted and "work" in lifted_by(agent):
        key = answer_key(agent)
        if key is None or session == answer_session(agent):  # the replay, which an answer ends
            return f"{name} is parked for this session's unstarted dispatch until the operator answers, this its replay"
    return ""


def dispatch_of(facts: TaskFacts, agent: Agent) -> Dispatch | None:
    """The dispatch of a session the task's newest session event reports, None when the task is not its to take: a task
    another live session holds keeps that holder, a Review task takes a rebind only, and the replay of the dispatch a
    parked task waits on, which never started, changes nothing."""
    name, roles = agent["id"], facts.roles
    seen = facts.session(name)
    if seen is None or seen.event != SESSION_DISPATCHED or not seen.session:
        return None
    session, state = seen.session, agent["state"]
    if why := undispatched(facts, agent, session, seen.rebind):
        holder = facts.holder(name) or "none"
        return facts.journal(name, f"a dispatch of {session!r} to {name} was not acted on (holder {holder}): {why}")
    holder = _holding(facts, name, session)
    rebound = seen.rebind and state in (roles.attention, roles.review)  # its session runs on under a new id
    answered = False
    if state == roles.attention and not rebound:
        key = answer_key(agent)
        answered = key is not None and session != answer_session(agent)
        if key is None and (holder or start_criteria.unanswered(agent.get("start_criteria") or [])):
            facts.journal(name, f"{name} stays parked on its unanswered ask, dispatched again to {session}")
            return Dispatch(session, "hold" if holder else "pin", False, seen.at)  # an unanswered ask stays parked
    moving = state != roles.working and not rebound
    if holder and not moving:
        return Dispatch(session, "hold", False, seen.at)  # a holder from before the link store: the dispatch adopts it
    return Dispatch(session, "move" if moving else "rebind" if rebound else "pin", answered, seen.at)


def session_dispatched(facts: TaskFacts, agent: Agent) -> Held:
    """A session was dispatched to a Ready task, or to a Needs attention one the operator answered: it moves In, pinned."""
    dispatch = dispatch_of(facts, agent)
    if dispatch is None or dispatch.kind != "move":
        return None
    return (dispatch.session, dispatch.answered, dispatch.at), f"{DISPATCHED_NOTE} {dispatch.session} holds it."


def session_pinned(facts: TaskFacts, agent: Agent) -> Held:
    """A session was dispatched to a task that keeps its lane: it is pinned as the holder, or the holder it has is kept."""
    dispatch = dispatch_of(facts, agent)
    if dispatch is None or dispatch.kind == "move":
        return None
    return (dispatch.session, dispatch.kind, dispatch.at), ""


def park_ask(facts: TaskFacts, agent: Agent, failure: StartFailure) -> OperatorAsk:
    """The ask of a task parked for `failure`, which names a conflicting pull request first."""
    conflicting = pr_conflicting(facts, agent)
    why = (
        f"{failure.reason}. {conflicting[1]} Rebase it on {rebase_target(facts, agent)} first"
        if conflicting
        else failure.reason
    )
    return attention_ask(f"{agent['id']} {failure.what}", why, failure.options, failure.ask)


def stuck_on(facts: TaskFacts, agent: Agent, failure: StartFailure) -> StuckMark:
    """The stuck mark of a task parked for `failure`."""
    return {"ask": park_ask(facts, agent, failure), "lifted_by": list(failure.lifted_by)}


def _failure(facts: TaskFacts, agent: Agent) -> StartFailure | None:
    """The failure of a start the task needed, while the visit to its lane it was recorded in lasts."""
    failure = facts.start_failure(agent["id"])
    if failure is None or failure.visit not in (None, (agent["state"], entered(agent))):
        return None
    return failure


def failed_start(facts: TaskFacts, agent: Agent) -> Held:
    """A start the task needed could not be made: it is parked in Needs attention with the reason and the question."""
    failure = _failure(facts, agent)
    return None if failure is None else (failure.reason, stuck_on(facts, agent, failure))


def failed_start_board(facts: TaskFacts, agent: Agent) -> Held:
    """A start failed on the board's own fault and a deploy is declared that fixes it: the task waits on that deploy."""
    failure = _failure(facts, agent)
    if failure is None or not failure.board_fault or not facts.deploy_event():
        return None
    waits_on = " and ".join((*unmet(facts, agent), "the next StarPulse deploy"))
    return failure.reason, f"{agent['id']} {failure.what}: {failure.reason}. It waits on {waits_on}."


class Settle(NamedTuple):
    """An idle settle of a holder: its event, the key a wake is counted at, whether an awaited event ended since, and
    whether an answer or a move brought the task back."""

    seen: SessionEvent
    key: tuple[Any, ...]
    wait_ended: bool
    returned: bool


class IdleAnswer(NamedTuple):
    """What answering an idle settle needs: the settle (`seq`, `at`), the key a wake is counted at, and whether it wakes
    the holder at all."""

    seq: int
    key: tuple[Any, ...]
    wait_ended: bool
    at: float
    wake: bool


def _decided(agent: Agent, opened: list[tuple[int, str]]) -> bool:
    answered = agent.get("kind") == "decide" and answer_key(agent) is not None and not opened
    return answered and bool((agent.get("final_summary") or "").strip())


def declared_exit(facts: TaskFacts, agent: Agent) -> bool:
    """Whether a turn that ends on the working task `agent` leaves it with somewhere to go: a request the actor has not
    applied yet, a delivery or another awaited event, a dependency, a lifecycle rule that takes it, or a board that
    judges no idle holder of it."""
    return (
        bool(agent.get("frozen"))
        or not facts.idle_hooked()
        or facts.request(agent) is not None
        or facts.awaiting(agent) is not None
        or bool(unmet(facts, agent))
        or pr_ready(facts, agent) is not None
        or facts.ended_unproved(agent) is False
        or criteria_checked(facts, agent, ending=True) is not None  # the settle this stop brings closes it
        or _decided(agent, unresolved(agent.get("criteria", ())))
    )


def refusal_spent(refused_at: float) -> StartFailure:
    """The failure of a holder that ended its turn again with no progress after its stop was refused at `refused_at`."""
    at = f"{datetime.fromtimestamp(refused_at, PHOENIX):%Y-%m-%d %H:%M %Z}"
    why = f"{SPENT_REFUSAL}: its stop was refused {at}"
    return StartFailure(why, "made no progress after a refused stop", lifted_by=_NO_PROGRESS_LIFTS)


def settle_of(facts: TaskFacts, agent: Agent) -> Settle | None:
    """The settle of a working task's holder that is idle (ADR The Task Actor Is the One Owner of an Idle Task Holder): its
    session settled with no event awaited and no answer sent since, and no lifecycle rule takes the task. A settle an
    awaited event holds is not idle."""
    name, roles, visit = agent["id"], facts.roles, entered(agent)
    if agent["state"] == roles.working and facts.awake(name) and facts.wait_ended(name):
        facts.forget_nudges(name)  # the wait it settled on ended with its holder at work: that holder settles anew
        return None
    seen = facts.session(name)
    left = facts.left_lane(name)
    # a task an answer or a move brought back from a parked lane has an idle holder, whatever it last said
    returned = bool(left) and left in (roles.attention, roles.waiting, roles.done) and (seen is None or seen.at < visit)
    idle = seen is not None and seen.event == SESSION_SETTLED and not seen.waiting
    if not (idle or returned) or agent["state"] != roles.working or agent.get("frozen") or not facts.idle_hooked():
        return None
    if seen is None or returned:
        seen = SessionEvent(SESSION_SETTLED, "", visit, seq=seen.seq if seen else 0)
    elif seen.at < visit and left:
        return None  # a settle of an earlier visit: the claim or send-back told the holder
    if (seen.seq, seen.at) <= facts.settle_answered(name):
        return None  # a settle is answered once: a later derivation of the task is no second settle
    if facts.answered_since(name, seen.at) or facts.awake(name) or facts.busy(name):
        return None
    if returned and facts.mid_turn(name):
        return None  # a reply exported mid-turn stops the session, not its turn
    if returned:
        key = answer_key(agent)
        # the claim tells the answering holder only while its turn runs: one heard to settle since was told nothing
        unheard = idle and bool(agent["assignee"]) and agent["assignee"] == answer_session(agent)
        if key is not None and facts.answer_spent(name, key) and not unheard:
            return None  # its claim told the holder, and a resume on top costs the answering session a turn
    if awaited := facts.awaiting(agent, lenses=False):  # a lens in flight is the holder's busy, not a hold
        facts.hold_await(name, awaited)
        return None
    if _decided(agent, unresolved(agent.get("criteria", ()))):
        return None  # the answer and the final summary end a decide task whose criteria are all met
    if facts.ended_unproved(agent) is False:
        return None  # a lifecycle rule takes it, or a merge GitHub has not timed settles on its next read
    return Settle(seen, facts.nudge_key(agent), facts.wait_ended(name), returned)


class Lost(NamedTuple):
    """The loss of a task's holder, still to be answered: how it is resumed (`key`, `count` its one try's tally), and the
    failure that parks the task when it has been resumed and was lost again with no progress."""

    seq: int
    operators: bool
    owed: bool
    unreachable: bool
    key: tuple[Any, ...]
    count: int
    spent: StartFailure | None
    boot: float
    parked: bool = False
    stays_closed: bool = False  # a parked holder's one reopen ended with no turn run in it


def _unwatched(facts: TaskFacts, agent: Agent, operators: bool) -> bool:
    return (
        not (operators or agent["state"] == facts.roles.working) or bool(agent.get("frozen")) or not facts.idle_hooked()
    )


def _fresh_end(facts: TaskFacts, name: str, seen: SessionEvent | None) -> bool:
    return (
        seen is not None
        and seen.event == SESSION_ENDED
        and seen.seq > facts.lost_answered(name)
        # the end of a session the task has replaced is no loss of its holder: one that does not hold the task, or one
        # that does under another id while the holder still runs
        and not (
            seen.session
            and (held := facts.holder(name))
            and (not facts.holds(name, seen.session) or (held != seen.session and not facts.holder_gone(name)))
        )
    )


def _resume_taken(facts: TaskFacts, agent: Agent, memory: Mapping[str, Any], fresh: bool) -> bool:
    if facts.restarting(agent):
        return True  # the restart's client resumes it, and takes one it never does as lost
    if memory.get("ending"):
        return True  # the holder's next conversation has the start bound to appear
    return (
        not fresh and bool(memory.get("awaited")) and facts.awake(agent["id"])
    )  # a held resume whose holder works again


def _resumed_once(memory: Mapping[str, Any], operators: bool, rebooted: bool) -> bool:
    mark = memory.get("resumed")  # a lane's mark, "operator" or an older "review", binds that lane's resume only
    return bool(mark) and (operators or not isinstance(mark, str)) and not rebooted


def _boot_of(seen: SessionEvent | None, fresh: bool) -> float:
    return seen.boot if fresh and seen is not None else 0.0


def _no_work(facts: TaskFacts, agent: Agent, opened: list[tuple[int, str]], unreachable: bool) -> bool:
    if not agent["prs"]:
        return not opened and not unreachable
    return facts.ended_unproved(agent) is False  # a lifecycle rule takes it, or a merge GitHub has not timed settles


def _resume_key(agent: Agent, progress: Any, opened: list[tuple[int, str]], operators: bool) -> tuple[Any, ...]:
    if operators:
        return (agent["state"], progress)
    return (tuple(resolved(item) for item in agent.get("criteria", ())), progress) if opened else progress


def lost_of(facts: TaskFacts, agent: Agent) -> Lost | None:
    """The loss of the holder of a task In Progress, Review or Needs attention that has no live session and has not been
    answered: the session's end (a stop of a restart, a replay of an end a resume answered, and an end in a lane that
    resumes nothing are no loss), or an owed start, a release or a nudge no session could take. A task in Review, whose
    session review-fix needs, is resumed once whatever work is left; one in Needs attention, whose session waits for the
    operator's answer, once until a turn runs in it, then left closed; a task In Progress is resumed once while it has
    work, and parks on the next loss with no progress."""
    name, roles, state = agent["id"], facts.roles, agent["state"]
    parked = state == roles.attention
    operators = parked or state == roles.review
    if _unwatched(facts, agent, operators):
        return None
    memory = facts.memory(name)
    seen = facts.session(name)
    fresh = _fresh_end(facts, name, seen)
    if not (fresh or memory.get("lost")) or _resume_taken(facts, agent, memory, fresh):
        return None
    boot = _boot_of(seen, fresh)
    rebooted = boot > float(memory.get("rebooted") or 0)
    unreachable = bool(memory.get("unreachable"))
    resumed = _resumed_once(memory, operators, rebooted)
    owed = not operators and bool(memory.get("release_due"))
    seq = seen.seq if seen is not None else 0
    if resumed and not owed:
        if unreachable and not operators and not facts.starting(name):  # a sent start has its bound to arrive
            facts.journal(name, f"{name} holder unreachable after its one resume", warning=True)
            failure = StartFailure("its holder is unreachable after its one resume", "has no holder route")
            return Lost(seq, operators, owed, unreachable, (), 1, failure, boot)
        return None  # its one resume is sent: an end heard before any session started since is the end it answered
    if parked:
        spent_reopen = bool(memory.get("reopened")) and not rebooted
        if spent_reopen and not fresh:
            return None  # said once, at the end that closed it
        return Lost(seq, operators, False, unreachable, (), 0, None, boot, parked, spent_reopen)
    opened = unresolved(agent.get("criteria", ()))
    if not operators:
        if not owed and _no_work(facts, agent, opened, unreachable):  # a release owes its session whatever work is left
            return None
        if awaited := facts.awaiting(agent):
            facts.hold_resume(name, awaited, unreachable)
            return None
    progress = facts.progress(agent)
    key = _resume_key(agent, progress, opened, operators)
    count = 0 if rebooted else facts.resumes(name, key)
    spent = _phase_spent(facts, agent, operators or rebooted)
    if count >= ONE_RESUME:
        if operators:
            return None
        spent = StartFailure(SPENT_RESUME, "keeps ending", lifted_by=_NO_PROGRESS_LIFTS)
    return Lost(seq, operators, owed, unreachable, key, count, spent, boot)


def _phase_spent(facts: TaskFacts, agent: Agent, exempt: bool) -> StartFailure | None:
    """The failure of a working holder resumed `PHASE_RESUMES` times in its phase with no phase-final event; None before,
    or when `exempt` (an operator's lane, a host boot)."""
    if exempt:
        return None
    phase, resumes = facts.phase_resumes(agent)
    if resumes < PHASE_RESUMES:
        return None
    return StartFailure(
        f"its holder was resumed {resumes} times in its {phase} phase with no phase-final event", "keeps ending"
    )


def session_lost(facts: TaskFacts, agent: Agent) -> Held:
    """The holder lost its session with its one resume unspent: it is resumed, once. A parked holder whose reopen is
    spent holds it once more, for the actor to say the task stays closed."""
    lost = lost_of(facts, agent)
    if lost is None or lost.spent is not None:
        return None
    return (lost.seq, lost.key, lost.unreachable, lost.owed, lost.boot), ""


def session_lost_spent(facts: TaskFacts, agent: Agent) -> Held:
    """The holder lost its session again after its one resume with no progress: the task is parked in Needs attention."""
    lost = lost_of(facts, agent)
    if lost is None or lost.spent is None:
        return None
    return (lost.seq, "spent"), stuck_on(facts, agent, lost.spent)


def session_open(facts: TaskFacts, agent: Agent) -> Held:
    """The session of a task out of the working lane settled or ended: the start waiting for it is withdrawn and, in a lane
    that ends sessions, the session is ended. An end in Needs attention or Review ends nothing more: Review resumes it,
    Needs attention waits for the operator's answer."""
    seen, roles = facts.session(agent["id"]), facts.roles
    if seen is None or seen.event not in (SESSION_SETTLED, SESSION_ENDED) or agent["state"] == roles.working:
        return None
    if seen.event == SESSION_ENDED and agent["state"] in (roles.attention, roles.review):
        return None
    return seen.seq, ""


def settled_idle(facts: TaskFacts, agent: Agent) -> Held:
    """The holder settled idle: the settle is answered once. Only an ended wait, or an answer or a move that brought
    the task back, wakes it; any other idle holder was told by its refused stop (`TaskActor.turn_end`)."""
    settle = settle_of(facts, agent)
    if settle is None:
        return None
    seen, wake = settle.seen, settle.wait_ended or settle.returned
    return IdleAnswer(seen.seq, settle.key, settle.wait_ended, seen.at, wake), ""


def stalled(facts: TaskFacts, name: str, since: str) -> str:
    """The stall a park after a spent nudge names: the nudge, when it was sent, and `since`, what never followed it."""
    at = facts.nudged_at(name)
    sent = f", sent {datetime.fromtimestamp(at, PHOENIX):%Y-%m-%d %H:%M %Z}" if at else ""
    return f"{SPENT_NUDGE}{sent}: {since}"


def nudge_spent(facts: TaskFacts, agent: Agent, opened: list[tuple[int, str]]) -> StartFailure:
    """The failure of a holder silent after its one nudge: it names the nudge, when it was sent, that no progress
    followed and a standing Review refusal."""
    name = agent["id"]
    refusal = facts.refusal(name)
    refused = f". {refusal}" if refusal else ""
    if opened:
        listing = "; ".join(f"#{number} {text}" for number, text in opened)
        return StartFailure(
            stalled(facts, name, "no criterion checked or struck through, phase event or new head followed") + refused,
            "has open criteria",
            f"Open: {listing}. Which will you resolve, strike through or rescope?",
            lifted_by=("wait",),
        )
    return StartFailure(
        f"{stalled(facts, name, 'no phase event or new head followed')}; {facts.fault_seen(agent)}{refused}",
        "was nudged with no progress",
        lifted_by=_NO_PROGRESS_LIFTS,
    )


#: Each fact kind a lane's `waits` name, and the function that answers it.
FACTS: dict[str, Callable[[TaskFacts, Agent], Held]] = {
    "pr_terminal": pr_terminal,
    "pr_merged": pr_merged,
    "pr_closed_unmerged": pr_closed_unmerged,
    "pr_closed_unmerged_complete": pr_closed_unmerged_complete,
    "pr_merged_unfinished": pr_merged_unfinished,
    "pr_ready": pr_ready,
    "criteria_checked": criteria_checked,
    "pr_failing": pr_failing,
    "pr_draft": pr_draft,
    "pr_conflicting": pr_conflicting,
    "phase_resumed": phase_resumed,
    "operator_pushback": operator_pushback,
    "wait_requested": wait_requested,
    "ask_requested": ask_requested,
    "archive_requested": archive_requested,
    "landed_requested": landed_requested,
    "close_requested": close_requested,
    "freeze_requested": freeze_requested,
    "unfreeze_requested": unfreeze_requested,
    "move_requested": move_requested,
    "deps_done": deps_done,
    "deps_done_with_pr": deps_done_with_pr,
    "deps_done_asked": deps_done_asked,
    "deps_done_unasked": deps_done_unasked,
    "answer_recorded": answer_recorded,
    "deps_unresolved": deps_unresolved,
    "criteria_met": criteria_met,
    "owner_stale": owner_stale,
    "overdue": overdue,
    "session_ended": ended_session,
    "session_dispatched": session_dispatched,
    "session_pinned": session_pinned,
    "session_open": session_open,
    "session_lost": session_lost,
    "session_lost_spent": session_lost_spent,
    "settled_idle": settled_idle,
    "start_failed": failed_start,
    "start_failed_board": failed_start_board,
}
