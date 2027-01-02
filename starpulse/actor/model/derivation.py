"""The task actor's fact functions: a pure derivation over the lane checks, reading and writing through `TaskFacts`.

A fact function answers `(proof, comment)` when the fact holds for a task, else None. A move condition reads the stored
fields of `FIELDS`, each worked out by such a function (`move_rules` judges the condition). It imports nothing that does
I/O:
every read of the board, the pull request store, the holder probe or the actor's own memory is a `TaskFacts` read,
and every effect (a hold comment, the unsettled flag, the pin and held sets) a `TaskFacts` command, so the actor's
adapter alone touches the world (ADR Every Task State Re-Derives on One Trigger Set Through the Task Actor).
"""

import re
from collections.abc import Callable, Collection, Mapping, Sequence
from datetime import UTC, datetime, tzinfo
from typing import Any, NamedTuple, Protocol

from starpulse.actor.model.met import PULLS, names_approval
from starpulse.board.model import start_criteria
from starpulse.board.model.acceptance import open_criteria as unresolved
from starpulse.board.model.acceptance import open_sign_off, resolved, struck, worded
from starpulse.board.model.markdown import attention_ask, close_comment
from starpulse.board.model.writes import HELD, MERGE_EVIDENCE, LaneRequest
from starpulse.contracts.tasks.operator_ask import (
    SPENT_NUDGE,
    SPENT_REFUSAL,
    SPENT_RESUME,
    Lift,
    OperatorAsk,
    StuckMark,
    render,
    unasked,
)
from starpulse.contracts.values.pull_values import CheckState, ChecksVerdict, Conflict
from starpulse.contracts.values.task_values import AskCase, Choice, LiftName, ProofKind
from starpulse.machine_engine.model.state_roles import StateRoles

#: The failed run kinds of a start a task needed and could not have. A policy's rule on a kind says what happened and
#: asks the operator; the actor parks no task for one.
START_FAULT = "start_fault"
RELEASE_FAULT = "release_fault"
RESUME_FAULT = "resume_fault"
DISPATCH_FAULT = "dispatch_fault"
RESTART_FAULT = "restart_fault"
START_FAULTS = (START_FAULT, RELEASE_FAULT, RESUME_FAULT, DISPATCH_FAULT, RESTART_FAULT)
#: The opening of the comment the actor writes as it pins a dispatched session.
DISPATCHED_NOTE = "Dispatched:"
#: The opening of the comment that answers an archive request whose pull request merged.
ARCHIVE_DROPPED = "Archive request dropped:"
#: The opening of the comment the actor makes as it moves an answered task on.
ANSWERED_NOTE = "Answered:"
#: The opening of the reason a task is held from Done: its merge has not reached the default branch.
DONE_HELD = "Held from Done:"
#: Why an open pull request is held from Review: the task has a criterion it still owes.
OPEN_CRITERIA_HOLD = "has open criteria"
#: The pull request states that end a pull request.
TERMINAL = ("MERGED", "CLOSED")
#: A service level expectation counts in days; a deadline is in seconds.
DAY_S = 86_400.0
#: The comment a failure's owner closes with when its rule names none.
OWNER_CLOSED = "Closed: main passed its required checks at {sha} and no open task waits on this failure."

Agent = dict[str, Any]
Held = tuple[Any, str | OperatorAsk | StuckMark] | None


SESSION_ENDED = "SESSION_ENDED"
#: A session a dispatch replaced, or one ended in a lane that ends sessions: its lease ends, and no holder is lost.
SESSION_REPLACED = "SESSION_REPLACED"
SESSION_DISPATCHED = "SESSION_DISPATCHED"
SESSION_SETTLED = "SESSION_SETTLED"
#: The resumes or wakes a task's holder is owed at one progress: a loss after it parks the task.
ONE_RESUME = 1
#: What lifts the mark of a holder that made no progress: finished work, or a wait that replaces it.
NO_PROGRESS_LIFTS: tuple[Lift, ...] = (LiftName.PULL_REQUEST, LiftName.WAIT)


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
    case: str = ""  # which of its rule's words to ask, beside the plain ones
    criteria: str = ""  # the open criteria those words may name
    board_fault: bool = False
    visit: tuple[str, float] | None = None
    #: The failed run kind of a start that could not be had, which a rule moves; empty when the actor parks the task.
    fault: str = ""
    #: What lifts the park's stuck mark with no operator answer.
    lifted_by: tuple[Lift, ...] = (LiftName.PULL_REQUEST,)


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
    def roles(self) -> StateRoles: ...
    @property
    def board_repo(self) -> str: ...

    def now(self) -> float: ...
    def zone(self) -> tzinfo: ...
    def render_approval(self) -> str: ...
    def words(self, fact: str, lane: str) -> Mapping[str, Any]: ...
    def sle(self, lane: str) -> Mapping[str, int]: ...
    def record(self, url: str) -> dict[str, Any] | None: ...
    def head_pushed_at(self, url: str) -> float: ...
    def citers(self, repo: str, number: int) -> Collection[str]: ...
    def delivered(self, name: str) -> Sequence[str]: ...
    def own_prs(self, agent: Agent) -> list[str]: ...
    def awaits_merge(self, agent: Agent) -> bool: ...

    def work_merged(self, agent: Agent) -> bool | None: ...

    def merge_hold(self, agent: Agent) -> str | None: ...

    def unmerged_work(self, agent: Agent) -> Mapping[str, dict[str, Any] | None] | None: ...

    def landed(self, record: dict[str, Any]) -> bool: ...
    def memory(self, name: str) -> Mapping[str, Any]: ...
    def request(self, agent: Agent) -> LaneRequest | None: ...
    def dependency_needs(self, name: str) -> Sequence[str]: ...
    def started(self, name: str) -> bool: ...
    def alive(self, name: str) -> bool | None: ...
    def owns_failure(self, name: str) -> bool: ...
    def mid_turn(self, name: str) -> bool: ...
    def main_green(self) -> str | None: ...
    def is_open(self, name: str) -> bool: ...
    def has_ended(self, name: str) -> bool: ...
    def task_id(self, key: str) -> str: ...
    def resolved_subject(self, alert: str) -> str: ...
    def is_archived(self, name: str) -> bool: ...
    def task(self, name: str) -> dict[str, Any] | None: ...
    def open_dependencies(self) -> list[dict[str, Any]]: ...
    @property
    def delivery_phase(self) -> str | None: ...
    def machine_task(self, phase: str, name: str) -> dict[str, Any] | None: ...

    def delivering(self, name: str) -> bool: ...
    def delivery_running(self, name: str) -> bool: ...

    def phases(self) -> list[str]: ...
    def waiting_on(self, agent: Agent) -> str | None: ...
    def heard(self, name: str) -> Sequence[str]: ...
    def session(self, name: str) -> SessionEvent | None: ...
    def holder(self, name: str) -> str: ...
    def recorded(self, name: str) -> str: ...
    def refused(self, name: str, session: str, *, taken: bool) -> None: ...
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
    def awaiting(self, agent: Agent, lenses: bool = True, bounded: bool = False) -> dict[str, Any] | None: ...
    def start_owed(self, agent: Agent) -> bool: ...
    def hold_start(self, name: str) -> None: ...
    def hold_await(self, name: str, awaited: dict[str, Any]) -> None: ...
    def busy(self, name: str) -> bool: ...
    def left_lane(self, name: str) -> str: ...
    def answer_spent(self, name: str, key: str) -> bool: ...
    def answered_since(self, name: str, at: float) -> bool: ...
    def ended_unproved(self, agent: Agent) -> bool | None: ...
    def nudge_key(self, agent: Agent) -> tuple[Any, ...]: ...
    def resumes(self, name: str, key: tuple[Any, ...]) -> int: ...
    def phase_resumes(self, agent: Agent) -> tuple[str, int]: ...
    @property
    def phase_resume_limit(self) -> int: ...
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
    def keep_fields(self, name: str, values: Mapping[str, Any]) -> None: ...
    def untime_merge(self, name: str, record: Mapping[str, Any]) -> None: ...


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
    """Whether the dependency has ended, or is archived: the Board's dependency test."""
    return facts.has_ended(dependency)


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


def owed(facts: TaskFacts, agent: Agent) -> list[tuple[int, str]]:
    """The word criteria the task still owes before Review, each as its number and text: neither checked nor struck
    through, and not opening with the render approval, which the merge checks before a Review or Needs attention task
    closes. An event or a sign-off meets its criterion later."""
    criteria = filter(worded, agent.get("criteria", ()))
    phrase = facts.render_approval()
    return [(n, text) for n, text in unresolved(criteria) if not names_approval(text, phrase)]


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
_UNREADY = {
    ChecksVerdict.PENDING: CheckState.PENDING,
    ChecksVerdict.FAILED: CheckState.FAILING,
    ChecksVerdict.PASSED: CheckState.PASSED,
}


def why_unready(record: dict[str, Any], held: bool, stale: bool = False) -> list[str]:
    """The conditions that keep a pull request record from being ready: draft, conflicting, a conflict verdict still
    unknown, checks that are not passed, a criterion the task still owes, or a head not pushed since the pushback."""
    verdict = record["verdict"]
    return [
        reason
        for reason, holds in (
            ("draft", verdict["draft"]),
            ("conflicting", verdict["conflict"] == Conflict.CONFLICTED),
            ("mergeability not settled", verdict["conflict"] == Conflict.UNKNOWN),
            (f"checks {_UNREADY[verdict['checks']]}", verdict["checks"] != ChecksVerdict.PASSED),
            (OPEN_CRITERIA_HOLD, held),
            ("head not pushed since the pushback", stale),
        )
        if holds
    ]


def unready(facts: TaskFacts, agent: Agent) -> str | None:
    """Why each open pull request of the task's own delivery is not ready, else None."""
    held, stale = bool(owed(facts, agent)), unpushed(facts, agent)
    parts = []
    for url in facts.own_prs(agent):
        record = facts.record(url)
        if record is not None and record["state"] == "OPEN" and (why := why_unready(record, held, stale)):
            parts.append(f"{record['repo']}#{record['number']} {', '.join(why)}")
    return "; ".join(parts) or None


#: How long after the operator last wrote to a session it is kept, answered or not.
OPERATOR_WINDOW_S = 30 * 60


def window_end(operator_at: float | None, parked_at: float | None, now: float) -> float | None:
    """When the window that keeps a session after the operator's message at `operator_at` ends, None when none keeps it
    at `now`. A session that parked its own task at `parked_at`, after that message, is not kept: the conversation the
    window protects is over."""
    if operator_at is None or (parked_at or 0.0) > operator_at:
        return None
    return until if (until := operator_at + OPERATOR_WINDOW_S) > now else None


def _pull_proof(facts: TaskFacts, agent: Agent, proved: list[str]) -> str:
    """How the pull requests `proved` of a task ended, each with its page, and the cited ones that prove nothing."""
    parts = []
    for url in proved:
        record = facts.record(url)
        if record is None or record["state"] not in TERMINAL:
            continue
        link = f"PR #{record['number']}" if record["repo"] == facts.board_repo else url
        part = f"{record['repo']}#{record['number']} {record['state'].lower()}"
        if record["verdict"]["merge_commit"]:
            part += f" as {record['verdict']['merge_commit']}"
        parts.append(f"{part} ({link})")
    # the board's guard wants the evidence to name every cited pull request: a reference is named as one, not proof
    if references := [url for url in agent["prs"] if url not in proved]:
        parts.append(f"cites as a reference, not proof: {', '.join(references)}")
    return "; ".join(parts)


def work_floor(facts: TaskFacts, agent: Agent) -> float:
    """When the working lane's shipped work stops counting: the task's last entry other than an answer out of Needs
    attention, kept in memory on each entry. A task with none counts every merge: the feed's newest event time is no
    entry."""
    return facts.memory(agent["id"]).get("work_floor") or 0.0


def holder_at_work(facts: TaskFacts, name: str) -> bool:
    """Whether `name`'s live holder is still working, as it may yet deliver another change: its turn is open, its last
    settle waits on background work of its own, or a delivery run has not finished."""
    if facts.holder_gone(name):
        return False
    if facts.mid_turn(name):
        return True
    last_session_event = facts.session(name)
    if last_session_event is None:  # a run can be read before any event of the session that started it
        return facts.delivery_running(name)
    if last_session_event.event in (SESSION_ENDED, SESSION_REPLACED):
        return False
    in_background = last_session_event.event == SESSION_SETTLED and last_session_event.waiting
    return in_background or facts.delivery_running(name)


def _merged(facts: TaskFacts, agent: Agent) -> bool | None:
    """Whether a pull request that proves the task's work merged; None while one reads merged on an event's word alone,
    which the next read of GitHub settles."""
    merges = [
        record for url in proof_prs(facts, agent) if (record := facts.record(url)) and record["state"] == "MERGED"
    ]
    if any(not record["verdict"]["merged_at"] for record in merges):
        return None
    return bool(merges)


def owes_merge(facts: TaskFacts, agent: Agent) -> bool:
    """Whether the task is held from Done until its work merges, and it has not."""
    return facts.awaits_merge(agent) and not facts.work_merged(agent)


def _lifted(agent: Agent) -> bool:
    """Whether the task's finished work settles its ask: the actor's own, on a holder that made no progress, a start
    that failed or a sign-off since given."""
    return not {LiftName.WAIT, LiftName.WORK, LiftName.SIGN_OFF}.isdisjoint(lifted_by(agent))


def lifts_ask(facts: TaskFacts, agent: Agent) -> bool:
    """Whether a Needs attention task holds only an ask of the actor's own that finished work settles (`_lifted`)."""
    return agent["state"] == facts.roles.attention and _lifted(agent)


def _finished(facts: TaskFacts, agent: Agent, ending: bool, merged: bool = False) -> str | None:
    """The one close rule: every criterion is met or struck, or a task with none has its final summary or, held for its
    merge, `merged`. A task nothing proves, no criterion nor such a merge, needs a summary newer than the one it closed
    on before a reopen. Nothing closes while `holder_at_work`, unless its turn is `ending`."""
    criteria = agent.get("criteria", ())
    if unresolved(criteria):
        return None
    summary = (agent.get("final_summary") or "").strip()
    if not merged and all(map(struck, criteria)) and summary == facts.memory(agent["id"]).get("reopen_summary"):
        return None
    if not (criteria or summary or merged) or (not ending and holder_at_work(facts, agent["id"])):
        return None
    if len(criteria) > 1:
        return f"All {len(criteria)} criteria are met or struck."
    if criteria:
        return "Every criterion is met or struck (1)."
    if merged and not summary:
        return "The task has no criteria and its work merged."
    return "The task has no criteria and its final summary is recorded."


def finished_unmerged(facts: TaskFacts, agent: Agent, *, ending: bool = False) -> tuple[str, str] | None:
    """The statement when a task with no merged pull request is finished (`_finished`), else None. A Needs attention
    task whose ask its live holder has yet to act on stays."""
    if _merged(facts, agent) is not False or (statement := _finished(facts, agent, ending)) is None:
        return None
    name = agent["id"]
    held = agent["state"] == facts.roles.attention and operator_asked(facts, agent) and not _lifted(agent)
    if held and facts.holder(name) and not facts.holder_gone(name):
        return None
    if facts.awaits_merge(agent):
        _note_unlanded(facts, agent)
        return None
    return statement, statement


def _owed_by(facts: TaskFacts, url: str, record: Mapping[str, Any] | None) -> str:
    """What the unmerged pull request `record` still owes a merge hold, "" while GitHub has yet to say."""
    if record is None:
        return ""
    link = f"PR #{record['number']}" if record["repo"] == facts.board_repo else url
    if record["state"] == "OPEN":
        return f"{link} is still open: merge it or remove its link"
    if record["state"] == "CLOSED":
        return f"{link} closed without merging: merge it or a replacement from its branch, or remove its link"
    if not record["verdict"]["merged_at"]:
        return ""
    return f"{link} merged into {record['verdict']['base']}, not main: merge that branch into main"


def _note_held(facts: TaskFacts, agent: Agent, work: Mapping[str, dict[str, Any] | None] | None) -> None:
    """Record what the merge hold still waits on in `work` and what ends the wait, under the hold's name, whose words
    say how a task with nothing to deliver is excused. Nothing is said while a read of GitHub is still owed."""
    if work is None:
        missing = ["it has no pull request since it last opened: link the one that delivers its work"]
    else:
        missing = [_owed_by(facts, url, record) for url, record in work.items()]
    if missing and all(missing):
        facts.note_hold(agent, (f"{'; '.join(missing)} (policy: {facts.merge_hold(agent)})",), DONE_HELD)


def _note_unlanded(facts: TaskFacts, agent: Agent) -> None:
    """Record why a task whose pull requests have all ended still waits on its merge: under a merge hold, each of its work
    that did not merge, or that it has none; else one merged into a branch that is not on the default one."""
    if facts.awaits_merge(agent):
        work = facts.unmerged_work(agent)
        # an open one is its own reason: the task waits for its merge
        if not any(record and record["state"] == "OPEN" for record in (work or {}).values()):
            _note_held(facts, agent, work)
        return
    urls = proof_prs(facts, agent)
    records = [(url, record) for url in urls if (record := facts.record(url)) and record["state"] in TERMINAL]
    if len(records) != len(urls):
        return
    for url, record in records:
        if record["state"] == "MERGED" and record["verdict"]["merged_at"] and not facts.landed(record):
            link = f"PR #{record['number']}" if record["repo"] == facts.board_repo else url
            facts.note_hold(agent, (f"{link} merged into {record['verdict']['base']}, not main",), DONE_HELD)
            return


def finished_merge(facts: TaskFacts, agent: Agent, *, ending: bool = False) -> tuple[str, str] | None:
    """The merge evidence when a task with a merged pull request is finished (`_finished`), else None: it passes through
    Review, where the same fact closes it."""
    if not _merged(facts, agent):
        return None
    held = facts.awaits_merge(agent)
    unmerged = held and not facts.work_merged(agent)
    if unmerged or _finished(facts, agent, ending, merged=held) is None:
        # a merge that waits for its holder's turn says nothing of how fast the actor moves one
        if holder_at_work(facts, agent["id"]) and (merge := latest_merge(facts, agent)):
            facts.untime_merge(agent["id"], merge[1])
        # with no pull request since it last opened, the work may still be under way: only a finished task is told
        waiting = unmerged and (facts.unmerged_work(agent) is not None or _finished(facts, agent, ending) is not None)
        if waiting or _awaits_pulls(_proofs(agent)):
            _note_unlanded(facts, agent)
        return None
    proof = _pull_proof(facts, agent, proof_prs(facts, agent))
    return proof, f"{MERGE_EVIDENCE} {proof}"


def _unmerged(facts: TaskFacts, agent: Agent) -> bool:
    """Whether the task is held for its merge and a pull request of its work has not merged, which holds the actor's
    closes that ask no criterion, and records why; one with no pull request has nothing such a close would leave
    behind."""
    if not (facts.awaits_merge(agent) and (work := facts.unmerged_work(agent))):
        return False
    _note_held(facts, agent, work)
    return True


def _proofs(agent: Agent) -> list[Mapping[str, Any]]:
    """The task's open sign-off and event criteria."""
    return [each for each in agent.get("criteria", ()) if not worded(each) and not resolved(each)]


def _awaits_pulls(proofs: list[Mapping[str, Any]]) -> bool:
    return any(each.get("machine") == PULLS for each in proofs)


def _open_proof(facts: TaskFacts, agent: Agent, ending: bool) -> list[Mapping[str, Any]]:
    """The sign-off and event criteria a started task still waits on once the agent's part is done: every word criterion
    met or struck, no pull request of its own left to merge, review or ask about, and none waiting on its pull request.
    In the working lane the holder's turn has ended since the task entered it, unless it is `ending` now."""
    name, proofs = agent["id"], _proofs(agent)
    if not proofs or owed(facts, agent) or _awaits_pulls(proofs) or not facts.started(name):
        return []
    records = [facts.record(url) for url in facts.own_prs(agent)]
    if any(record is None or record["state"] == "OPEN" for record in records):
        return []
    if closed_pulls(facts, agent) is not None:
        return []
    if not ending:
        if holder_at_work(facts, name):
            return []
        seen = facts.session(name)
        rested = agent["state"] != facts.roles.working or facts.holder_gone(name)
        settled = seen is not None and seen.at >= entered(agent) and seen.event in (SESSION_SETTLED, SESSION_ENDED)
        if not (rested or settled):
            return []
    if owes_merge(facts, agent):  # asked last, so a task the hold alone keeps from its proof is told why
        _note_unlanded(facts, agent)
        return []
    return proofs


def _filled(text: str, values: Mapping[str, str]) -> str:
    return re.sub(r"\{(\w+)\}", lambda found: values.get(found[1], found[0]), text)


def _asked(facts: TaskFacts, agent: Agent, fact: str, said: str, case: str = "", **values: str) -> OperatorAsk:
    """The ask the rule on `fact` in the task's lane carries, the words of its `case` over them and each `{name}` filled
    from `values`; a rule with none leaves `said` as all that happened."""
    if not (ask := facts.words(fact, agent["state"]).get("ask")):
        return unasked(said)
    ask = {**ask, **{key: text for key, text in (ask.get("cases") or {}).get(case, {}).items() if text}}
    values["task"] = agent["id"]
    return attention_ask(
        _filled(ask["happened"], values),
        _filled(ask["blocker"], values),
        [_filled(option, values) for option in ask["options"]],
        _filled(ask["question"], values),
    )


def unmet_sign_off(facts: TaskFacts, agent: Agent, *, ending: bool = False) -> tuple[str, OperatorAsk] | None:
    """The open sign-off criteria and the ask that puts them to the operator, else None."""
    signs = [each for each in _open_proof(facts, agent, ending) if each["proof"] == ProofKind.SIGN_OFF]
    if not signs:
        return None
    listed = "; ".join(f"#{each['n']} {each['text']}" for each in signs)
    return listed, _asked(facts, agent, "unmet_sign_off", listed, criteria=listed)


def unproven(facts: TaskFacts, agent: Agent, *, ending: bool = False) -> tuple[str, str] | None:
    """The open event criteria a finished task waits on when no sign-off is open, else None."""
    proofs = _open_proof(facts, agent, ending)
    if not proofs or any(each["proof"] == ProofKind.SIGN_OFF for each in proofs):
        return None
    listed = "; ".join(f"#{each['n']} {each['text']}" for each in proofs)
    return listed, f"Waiting for {listed}."


def open_pull(facts: TaskFacts, agent: Agent) -> bool:
    """Whether a pull request that proves the task's work is still open. One not yet read may be."""
    records = map(facts.record, proof_prs(facts, agent))
    return any(record is None or record["state"] == "OPEN" for record in records)


def closes(facts: TaskFacts, agent: Agent) -> bool:
    """Whether a turn ending now on the task leaves a lifecycle rule to take it: it closes, or waits on its proof. An open
    pull request is still its holder's to finish, as a board rule may hold the close on it."""
    return not open_pull(facts, agent) and any(
        rule(facts, agent, ending=True) is not None
        for rule in (finished_unmerged, finished_merge, unmet_sign_off, unproven)
    )


def closed_unmerged(facts: TaskFacts, agent: Agent) -> tuple[str, OperatorAsk] | None:
    """The closed pull requests and the question when every pull request the task cites has ended and none merged:
    the operator picks a redelivery or the archive. A replacement the board knows of is why they closed."""
    proved = proof_prs(facts, agent)
    records = [facts.record(url) for url in proved]
    if not records or any(not record or record["state"] != "CLOSED" for record in records):
        return None
    case, pulls = "", ", ".join(proved)
    if replaced := _successors(facts, agent):
        case = AskCase.REPLACED if superseded(facts, agent) else AskCase.PARTLY_REPLACED
    return _pull_proof(facts, agent, proved), _asked(
        facts,
        agent,
        "closed_pulls",
        f"Closed without merging: {pulls}",
        case,
        pulls=pulls,
        replacements=", ".join(replaced),
    )


def superseded(facts: TaskFacts, agent: Agent) -> bool:
    """Whether each of the task's own pull requests has a successor (`_successors`)."""
    found = _successors(facts, agent)
    return bool(found) and len(found) == len(facts.own_prs(agent))


def _successors(facts: TaskFacts, agent: Agent) -> list[str]:
    """The successors of the task's own pull requests, at most one each: a later one in the same repository, on main,
    delivered by a task this one depends on or one citing the closed one, whatever lane or archive it has reached."""
    found: list[str] = []
    for url in facts.own_prs(agent):
        if not (closed := facts.record(url)):
            continue
        linked = {*agent["dependencies"], *facts.citers(closed["repo"], closed["number"])} - {agent["id"]}
        successor = next(
            (
                delivered
                for name in linked
                for delivered in facts.delivered(name)
                if (record := facts.record(delivered))
                and record["state"] == "MERGED"
                and record["repo"] == closed["repo"]
                and record["number"] > closed["number"]
                and facts.landed(record)
            ),
            None,
        )
        if successor is not None:
            found.append(successor)
    return found


def closed_pulls(facts: TaskFacts, agent: Agent) -> tuple[str, OperatorAsk] | None:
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


def question(agent: Agent) -> str:
    """The question a task's stored ask puts to the operator, empty with none."""
    return render(ask) if (ask := agent.get("ask")) else ""


def lifted_by(agent: Agent) -> Collection[str]:
    """What lifts the task's stuck mark, empty for a task with none."""
    return (agent.get("stuck") or {}).get("lifted_by", ())


def no_progress_ask(agent: Agent) -> bool:
    """Whether the task is stuck on a holder that made no progress: a wait or a no-PR close replaces its ask with no
    operator answer, as neither replaces an ask a session or the operator raised."""
    return LiftName.WAIT in lifted_by(agent)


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
    return bool(ask) and LiftName.PULL_REQUEST not in lifted_by(agent)


def ready_pulls(facts: TaskFacts, agent: Agent) -> tuple[str, str] | None:
    """`delivery_ready`, held in the working and attention lanes while `holder_at_work`: Review says the agent has
    stopped. A turn's end is judged on `delivery_ready`, as its holder is stopping."""
    ready = delivery_ready(facts, agent)
    held_lanes = (facts.roles.working, facts.roles.attention)
    if ready and agent["state"] in held_lanes and holder_at_work(facts, agent["id"]):
        return None
    return ready


def delivery_ready(facts: TaskFacts, agent: Agent) -> tuple[str, str] | None:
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
    held, stale = bool(owed(facts, agent)), unpushed(facts, agent)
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
    if not parts or held or facts.delivering(agent["id"]):
        return None
    proofs = _proofs(agent)
    # merged work with a sign-off or another tool's event still open waits on that, not on a review
    only_merged = all(part.endswith(" merged") for part in parts)
    if only_merged and proofs and not _awaits_pulls(proofs) and not owes_merge(facts, agent):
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
        lambda record: record["verdict"]["checks"] == ChecksVerdict.FAILED,
    )


def failing_pulls(facts: TaskFacts, agent: Agent) -> tuple[str, OperatorAsk] | None:
    """The open pull requests whose required checks failed, with the ask that says so, else None."""
    failing = pr_checks_failed(facts, agent)
    return failing and (failing[0], _asked(facts, agent, "failing_pulls", failing[1], reason=failing[1]))


def draft_pulls(facts: TaskFacts, agent: Agent) -> tuple[str, str] | None:
    """The open pull requests that are drafts, else None."""
    return open_pulls(facts, agent, "Pull request is a draft", lambda record: record["verdict"]["draft"])


def _conflicts(record: dict[str, Any]) -> bool:
    return record["verdict"]["conflict"] == Conflict.CONFLICTED


def conflicting_pulls(facts: TaskFacts, agent: Agent) -> tuple[str, str] | None:
    """The open pull requests that conflict with their base, else None."""
    return open_pulls(facts, agent, "Pull request conflicts with its base", _conflicts)


def rebase_target(facts: TaskFacts, agent: Agent) -> str:
    """The remote branch each conflicting open pull request of the task needs rebased on: its own base, not always main."""
    records = (facts.record(url) for url in facts.own_prs(agent))
    bases = sorted({r["verdict"]["base"] for r in records if r is not None and r["state"] == "OPEN" and _conflicts(r)})
    return " and ".join(f"origin/{base}" for base in bases)


def resumed_phase(facts: TaskFacts, agent: Agent) -> Held:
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
    held, stale = bool(owed(facts, agent)), unpushed(facts, agent)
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


def owed_criteria(facts: TaskFacts, agent: Agent) -> tuple[str, str] | None:
    """The criteria a Review task still owes, which an operator's pushback adds: the move they cause sends them back to
    the holder, whose session they wake. Checking or striking one through is the reply."""
    if not (open_ := owed(facts, agent)):
        return None
    listed = "; ".join(f"#{n} {text}" for n, text in open_)
    return listed, f"Sent back: open criteria {listed}"


def _requested(kind: str) -> Callable[[TaskFacts, Agent], Held]:
    """That the task's pending request is of `kind`: the request's version, and its words, the comment a move
    makes."""

    def requested(facts: TaskFacts, agent: Agent) -> Held:
        request = facts.request(agent)
        return (f"{kind}:{request.version}", request.reason) if request is not None and request.kind == kind else None

    return requested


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


def close_request(facts: TaskFacts, agent: Agent) -> Held:
    """The task's pending reasoned close, and the comment that records its reason and requester."""
    if (asked := facts.request(agent)) is None or asked.kind != "close" or _unmerged(facts, agent):
        return None
    return f"close:{asked.version}", close_comment(asked.reason, asked.by)


def archive_request(facts: TaskFacts, agent: Agent) -> Held:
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
    return (
        (f"archive:{answer['evidence']}", answer["evidence"]) if answer and answer["choice"] == Choice.ARCHIVE else None
    )


def requested_lane(facts: TaskFacts, agent: Agent) -> str:
    """The lane the task's pending move request names."""
    request = facts.request(agent)
    return request.lane if request is not None else ""


def move_request(facts: TaskFacts, agent: Agent) -> Held:
    """The pending move request: the request, and the words it gives, which the move records (only the operator's gives
    none, so such a move is recorded as made at the operator's request)."""
    held = _requested("move")(facts, agent)
    if held is None:
        return None
    return held[0], held[1] or f"Moved to {requested_lane(facts, agent)} at the operator's request."


def released(facts: TaskFacts, agent: Agent) -> Held:
    """The dependencies once every one is done and merged, an empty tuple when the task has none, and no Start
    Criteria gate it."""
    dependencies = tuple(agent["dependencies"])
    facts.pin_held(agent["id"], False)
    if unmet(facts, agent) or start_criteria.waits(agent["start_criteria"]) or _pinned(facts, agent):
        return None
    if _open_proof(facts, agent, False):
        return None  # its open proof is what it waits on
    comment = "Every dependency has merged."
    if ahead := early(facts, agent):
        comment = f"Stale dependency {', '.join(ahead)}: it stays open for criteria this task does not need. {comment}"
    return dependencies, comment


def _pinned(facts: TaskFacts, agent: Agent) -> bool:
    if waiting := facts.waiting_on(agent):
        facts.pin_held(agent["id"], True)
        facts.note_hold(agent, (waiting,))
    return bool(waiting)


def reviewable(facts: TaskFacts, agent: Agent) -> Held:
    """That the task cites a ready or merged pull request, which a state returns to Review rather than Ready.

    A started task parked out of Review or Needs attention resumes In Progress instead: its park asked for more work, so
    the pull request it cites is no reason to review it again."""
    if facts.started(agent["id"]) and facts.memory(agent["id"]).get("parked_out"):
        return None
    return (True, "") if ready_pulls(facts, agent) else None


def answer_key(agent: Agent) -> str | None:
    """What identifies the answer a Needs attention task carries: the evidence of its met `operator_answer` criterion;
    None with no answer, as for a Done task the feed publishes as a dot, which carries no criteria."""
    answer = start_criteria.answer_of(agent.get("start_criteria") or [])
    return None if answer is None else answer.get("evidence") or ""


def answer_session(agent: Agent) -> str:
    """The session whose turn the task's answer cites, empty with no answer or one recorded before sessions were kept."""
    answer = start_criteria.answer_of(agent["start_criteria"])
    return "" if answer is None else answer.get("session") or ""


def held_answer(agent: Agent) -> dict[str, Any] | None:
    """The task's recorded answer while the ask it met names a sign-off criterion still open: it keeps the task in Needs
    attention. None for any other."""
    answer = start_criteria.answer_of(agent.get("start_criteria") or [])
    ask = (answer or {}).get("ask")
    holds = isinstance(ask, dict) and "signOff" in ask and open_sign_off(agent.get("criteria", ()), ask["signOff"])
    return answer if holds else None


def unused_answer(facts: TaskFacts, agent: Agent) -> Held:
    """The answer a Needs attention task carries (`answer_key`), which a follow-up ask replaces. An answer the task
    already left the lane with moves nothing again, though a met criterion outlives the move. A `wait` answer never
    resumes: an open dependency, milestone or event wait parks the task (`unresolved_waits`), else it stays. Neither
    does one that leaves its ask's sign-off open (`held_answer`)."""
    section = answer_key(agent)
    if section is None or _chose_wait(agent) or held_answer(agent):
        return None
    if facts.memory(agent["id"]).get("spent_answer") == section:
        return None
    return section, f"{ANSWERED_NOTE} the question carries an answer."


def _chose_wait(agent: Agent) -> bool:
    return (start_criteria.answer_of(agent.get("start_criteria") or []) or {}).get("choice") == Choice.WAIT


def moot_question(facts: TaskFacts, agent: Agent) -> Held:
    """Why the task's unanswered ask no longer asks anything: every fix task it names has ended, or the alert it names
    has resolved. None for an ask naming neither."""
    if not (ask := unanswered(agent)):
        return None
    if (fixes := ask.get("fixes")) and all(facts.has_ended(facts.task_id(fix)) for fix in fixes):
        return tuple(fixes), f"Dropped the question: {', '.join(fixes)} ended."
    if (alert := ask.get("alert")) and (subject := facts.resolved_subject(alert)) in facts.heard(agent["id"]):
        return subject, f"Dropped the question: {alert} resolved."
    return None


def dependency_finished(facts: TaskFacts, agent: Agent) -> Held:
    """That a dependency of the task changed lane after the task entered its own, reaching Done or not: one already Done
    then, as on an operator's move there, never held it."""
    since = entered(agent)
    if not any((dep := facts.task(name)) and entered(dep) > since for name in agent["dependencies"]):
        return None
    return True, ""


def open_turn(facts: TaskFacts, agent: Agent) -> Held:
    """That the holder's turn is running, so no ask is put to the operator; a stuck holder's turn holds nothing."""
    name = agent["id"]
    return (True, "") if facts.mid_turn(name) and not facts.memory(name).get("stuck") else None


def questioned(facts: TaskFacts, agent: Agent) -> Held:
    """That a question is pending on the task."""
    return (True, "") if question(agent) else None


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


def past_deadline(facts: TaskFacts, agent: Agent) -> Held:
    """The deadline and the ask naming what gates the task, when it is past its service level
    expectation; None when nothing gates it, as `released` releases it."""
    due = deadline(facts, agent)
    now = facts.now()
    if not due or due[0] > now:
        return None
    gate = [*unmet(facts, agent), *(each["id"] for each in start_criteria.waits(agent["start_criteria"]))]
    if not gate:
        if not (pinned := facts.waiting_on(agent)):
            return None
        gate = [pinned]
    days, gated = str(int((now - entered(agent)) // DAY_S)), ", ".join(gate)
    said = f"Waiting {days} days, gated on {gated}"
    return due[0], _asked(facts, agent, "past_deadline", said, days=days, sle=due[1], gate=gated)


def heard_waits(facts: TaskFacts, agent: Agent) -> Held:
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


def unresolved_waits(facts: TaskFacts, agent: Agent) -> Held:
    """The dependencies that are not done, when there are any, else what an answered `wait` waits on
    (`_answered_waits`). A task `closed_pulls` asks about is held by that ask instead until an answer to it keeps
    the task open: waiting on a dependency would move it back out of Needs attention, or out of reach of the settle
    that archives or closes it."""
    open_ = unmet(facts, agent) or _answered_waits(facts, agent)
    if not open_ or ((closed := closed_pulls(facts, agent)) and not _keeps_open(agent, closed[1])):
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
    if not (answer := answer_to(agent, ask)) or answer["choice"] == Choice.ARCHIVE:
        return False
    ticks = tuple(resolved(criterion) for criterion in agent.get("criteria", ()))
    return answer["choice"] != Choice.OTHER or not ticks or not all(ticks)


def stale_owner(facts: TaskFacts, agent: Agent) -> tuple[str, str] | None:
    """The green main SHA and the closing note when the task owns a failure (`owner_source`), main passed its required
    checks, and no open task lists it as a dependency; a red main names no signature, so it closes nothing."""
    if not facts.owns_failure(agent["id"]):
        return None
    waited_on = any(
        agent["id"] in (name.split("#")[0] for name in each["dependencies"]) for each in facts.open_dependencies()
    )
    sha = None if waited_on else facts.main_green()
    if not sha or _unmerged(facts, agent):
        return None
    said = facts.words("stale_owner", agent["state"]).get("reason") or OWNER_CLOSED
    return sha, _filled(said, {"sha": sha, "task": agent["id"]})


def unmet(facts: TaskFacts, agent: Agent) -> tuple[str, ...]:
    """The dependencies that are neither done nor early: still open for what the task waits on."""
    ahead = early(facts, agent)
    return tuple(
        dependency
        for dependency in agent["dependencies"]
        if not cleared(facts, dependency) and dependency not in ahead and not owner_green(facts, dependency)
    )


def owner_green(facts: TaskFacts, dependency: str) -> bool:
    """Whether the dependency owns a failure (`owner_source`) and main passed its required checks: the failure no longer
    holds a task waiting on it, whatever lane the owner is in."""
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


def _holding(facts: TaskFacts, name: str, session: str, holder: str) -> str:
    # an ended holder keeps the task until a session takes it, `session` here
    return "" if holder and holder != session and facts.holder_gone(name) else holder


def _held_by_another(facts: TaskFacts, name: str, session: str) -> str:
    """The holder that keeps `name` from `session`, empty when none does."""
    holder = _holding(facts, name, session, facts.holder(name))
    return holder if holder and not facts.holds(name, session) else ""


def undispatched(facts: TaskFacts, agent: Agent, session: str, rebind: bool) -> str:
    """Why a dispatch of `session` leaves it without the task, empty when the task is its to take."""
    name, roles, state = agent["id"], facts.roles, agent["state"]
    if state not in (roles.ready, roles.attention, roles.working, roles.review):
        return f"{name}: the dispatch was not acted on: state {state}"
    if state == roles.review and not rebind:
        return f"{name} is in {roles.review}: only a resume is dispatched to it"
    if holder := _held_by_another(facts, name, session):
        return f"{name} is held by {holder}"
    unstarted = facts.memory(name).get("unstarted") == session
    if state == roles.attention and not rebind and unstarted and LiftName.WORK in lifted_by(agent):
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
        facts.refused(name, session, taken=bool(_held_by_another(facts, name, session)))
        holder = facts.holder(name) or "none"
        return facts.journal(name, f"a dispatch of {session!r} to {name} was not acted on (holder {holder}): {why}")
    # the actor's own record, not the session row: a dispatch's row is live before the actor writes the holder
    holder = _holding(facts, name, session, facts.recorded(name))
    rebound = seen.rebind and state in (roles.attention, roles.review)  # its session runs on under a new id
    answered = False
    if state == roles.attention and not rebound:
        key = answer_key(agent)
        answered = key is not None and session != answer_session(agent)
        unsettled = key is None and (holder or start_criteria.unanswered(agent.get("start_criteria") or []))
        if unsettled or held_answer(agent):
            facts.journal(name, f"{name} stays parked on its ask, dispatched again to {session}")
            return Dispatch(session, "hold" if holder else "pin", False, seen.at)  # an unanswered ask stays parked
    moving = state != roles.working and not rebound
    if holder and not moving:
        return Dispatch(session, "hold", False, seen.at)  # a holder from before the link store: the dispatch adopts it
    return Dispatch(session, "move" if moving else "rebind" if rebound else "pin", answered, seen.at)


def dispatch_in(facts: TaskFacts, agent: Agent) -> Held:
    """A session was dispatched to a Ready task, or to a Needs attention one the operator answered: it moves In, pinned."""
    dispatch = dispatch_of(facts, agent)
    if dispatch is None or dispatch.kind != "move":
        return None
    return (dispatch.session, dispatch.answered, dispatch.at), f"{DISPATCHED_NOTE} {dispatch.session} holds it."


def dispatch_held(facts: TaskFacts, agent: Agent) -> Held:
    """A session was dispatched to a task that keeps its lane: it is pinned as the holder, or the holder it has is kept."""
    dispatch = dispatch_of(facts, agent)
    if dispatch is None or dispatch.kind == "move":
        return None
    return (dispatch.session, dispatch.kind, dispatch.at), ""


def park_ask(facts: TaskFacts, agent: Agent, fact: str, failure: StartFailure) -> OperatorAsk:
    """The ask of a task `fact` parks for `failure`, which names a conflicting pull request first."""
    why = start_fault_reason(facts, agent, failure)
    said = f"{agent['id']} {failure.what}: {why}"
    values = {"what": failure.what, "reason": why, "criteria": failure.criteria}
    return _asked(facts, agent, fact, said, failure.case, **values)


def stuck_on(facts: TaskFacts, agent: Agent, fact: str, failure: StartFailure) -> StuckMark:
    """The stuck mark of a task `fact` parks for `failure`."""
    return {"ask": park_ask(facts, agent, fact, failure), "lifted_by": list(failure.lifted_by)}


def _failure(facts: TaskFacts, agent: Agent) -> StartFailure | None:
    """The failure of a start the task needed, while the visit to its lane it was recorded in lasts."""
    failure = facts.start_failure(agent["id"])
    if failure is None or failure.visit not in (None, (agent["state"], entered(agent))):
        return None
    return failure


def failed_start(facts: TaskFacts, agent: Agent) -> Held:
    """A nudge or a resume's progress the task needed could not be had: it is parked in Needs attention with the reason
    and the question. A start that could not be had is a failed run a policy's rule moves."""
    failure = _failure(facts, agent)
    if failure is None or failure.fault:
        return None
    return failure.reason, stuck_on(facts, agent, "failed_start", failure)


def start_fault_reason(facts: TaskFacts, agent: Agent, failure: StartFailure) -> str:
    """The reason kept for a start that never came, which names a conflicting pull request after it."""
    conflicting = conflicting_pulls(facts, agent)
    if not conflicting:
        return failure.reason
    return f"{failure.reason}. {conflicting[1]} Rebase it on {rebase_target(facts, agent)} first"


def board_start_failure(facts: TaskFacts, agent: Agent) -> Held:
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
    applied yet, a run a rule is still to start, a delivery or another awaited event, a dependency, a lifecycle rule that takes it, or a board that
    judges no idle holder of it."""
    return (
        bool(agent.get("frozen"))
        or not facts.idle_hooked()
        or facts.request(agent) is not None
        or facts.awaiting(agent, bounded=True) is not None
        or facts.start_owed(agent)
        or bool(unmet(facts, agent))
        or delivery_ready(facts, agent) is not None
        or facts.ended_unproved(agent) is False
        or closes(facts, agent)  # the settle this stop brings closes it or parks it on its proof
        or _decided(agent, unresolved(agent.get("criteria", ())))
    )


def refusal_spent(refused_at: float, zone: tzinfo) -> StartFailure:
    """The failure of a holder that ended its turn again with no progress after its stop was refused at `refused_at`."""
    at = f"{datetime.fromtimestamp(refused_at, zone):%Y-%m-%d %H:%M %Z}"
    why = f"{SPENT_REFUSAL}: its stop was refused {at}"
    return StartFailure(why, "made no progress after a refused stop", lifted_by=NO_PROGRESS_LIFTS)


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
    # a task an answer or a move brought back has an idle holder, whatever it last said; one released from waiting is
    # a policy's `wake` to answer, and with no such rule nothing tells its session
    returned = left in (roles.attention, roles.done) and (seen is None or seen.at < visit)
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
    if facts.start_owed(agent):
        facts.hold_start(name)
        return None
    if _decided(agent, unresolved(agent.get("criteria", ()))):
        return None  # the answer and the final summary end a decide task whose criteria are all met
    if closes(facts, agent) or facts.ended_unproved(agent) is False:
        return None  # a lifecycle rule takes it, or a merge GitHub has not timed settles on its next read
    if delivery_ready(facts, agent) is not None and not facts.refusal(name):
        return None  # its Review move is due: a holder woken now is left with no work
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
        return not opened and not unreachable and not owes_merge(facts, agent)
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
        spent = StartFailure(SPENT_RESUME, "keeps ending", lifted_by=NO_PROGRESS_LIFTS)
    return Lost(seq, operators, owed, unreachable, key, count, spent, boot)


def _phase_spent(facts: TaskFacts, agent: Agent, exempt: bool) -> StartFailure | None:
    """The failure of a working holder resumed `phase_resume_limit` times in its phase with no phase-final event, however
    much progress each session made, so a holder that keeps ending mid-phase is bounded; None before, or when `exempt`
    (an operator's lane, a host boot)."""
    if exempt:
        return None
    phase, resumes = facts.phase_resumes(agent)
    if resumes < facts.phase_resume_limit:
        return None
    return StartFailure(
        f"its holder was resumed {resumes} times in its {phase} phase with no phase-final event",
        "keeps ending",
        lifted_by=NO_PROGRESS_LIFTS,
    )


def lost_session(facts: TaskFacts, agent: Agent) -> Held:
    """The holder lost its session with its one resume unspent: it is resumed, once. A parked holder whose reopen is
    spent holds it once more, for the actor to say the task stays closed."""
    lost = lost_of(facts, agent)
    if lost is None or lost.spent is not None:
        return None
    return (lost.seq, lost.key, lost.unreachable, lost.owed, lost.boot), ""


def lost_again(facts: TaskFacts, agent: Agent) -> Held:
    """The holder lost its session again after its one resume with no progress: the task is parked in Needs attention."""
    lost = lost_of(facts, agent)
    if lost is None or lost.spent is None:
        return None
    return (lost.seq, "spent"), stuck_on(facts, agent, "lost_again", lost.spent)


def open_session(facts: TaskFacts, agent: Agent) -> Held:
    """The session of a task out of the working lane settled or ended: the start waiting for it is withdrawn and, in a lane
    that ends sessions, the session is ended. An end in Needs attention or Review ends nothing more: Review resumes it,
    Needs attention waits for the operator's answer."""
    seen, roles = facts.session(agent["id"]), facts.roles
    if seen is None or seen.event not in (SESSION_SETTLED, SESSION_ENDED) or agent["state"] == roles.working:
        return None
    if seen.event == SESSION_ENDED and agent["state"] in (roles.attention, roles.review):
        return None
    return seen.seq, ""


def idle_settle(facts: TaskFacts, agent: Agent) -> Held:
    """The holder settled idle: the settle is answered once. Only an ended wait, or an answer or a move that brought
    the task back, wakes it; any other idle holder was told by its refused stop (`TaskActor.turn_end`)."""
    settle = settle_of(facts, agent)
    if settle is None:
        return None
    seen, wake = settle.seen, settle.wait_ended or settle.returned
    return IdleAnswer(seen.seq, settle.key, settle.wait_ended, seen.at, wake), ""


def silent_session(facts: TaskFacts, agent: Agent) -> Held:
    """Never holds on a derivation: the actor's silence deadline decides it, when a watch binds it."""
    return None


def stalled(facts: TaskFacts, name: str, since: str) -> str:
    """The stall a park after a spent nudge names: the nudge, when it was sent, and `since`, what never followed it."""
    at = facts.nudged_at(name)
    sent = f", sent {datetime.fromtimestamp(at, facts.zone()):%Y-%m-%d %H:%M %Z}" if at else ""
    return f"{SPENT_NUDGE}{sent}: {since}"


def nudge_spent(facts: TaskFacts, agent: Agent, opened: list[tuple[int, str]]) -> StartFailure:
    """The failure of a holder silent after its one nudge: it names the nudge, when it was sent, that no progress
    followed and a standing Review refusal."""
    name = agent["id"]
    refusal = facts.refusal(name)
    refused = f". {refusal}" if refusal else ""
    if opened:
        events_only = all(
            each.get("proof") == ProofKind.EVENT for each in agent.get("criteria", ()) if not resolved(each)
        )
        listing = "; ".join(f"#{number} {text}" for number, text in opened)
        return StartFailure(
            stalled(facts, name, "no criterion checked or struck through, phase event or new head followed") + refused,
            "has open criteria",
            AskCase.OPEN_CRITERIA,
            listing,
            lifted_by=NO_PROGRESS_LIFTS if events_only else (LiftName.WAIT,),
        )
    return StartFailure(
        f"{stalled(facts, name, 'no phase event or new head followed')}; {facts.fault_seen(agent)}{refused}",
        "was nudged with no progress",
        lifted_by=NO_PROGRESS_LIFTS,
    )


#: Each stored field of a task a move condition reads that StarPulse works out, a member of the list `requests` as
#: `requests:<kind>`, and the function that does: None where the field holds nothing, else what identifies its value and
#: the words the move it causes records.
FIELDS: dict[str, Callable[[TaskFacts, Agent], Held]] = {
    "requests:wait": _requested("wait"),
    "requests:ask": _requested("ask"),
    "requests:archive": archive_request,
    "requests:close": close_request,
    "requests:freeze": _requested("freeze"),
    "requests:unfreeze": _requested("unfreeze"),
    "requests:move": move_request,
    "open_dependencies": unresolved_waits,
    "unblocked": released,
    "question": questioned,
    "open_turn": open_turn,
    "dependency_finished": dependency_finished,
    "reviewable": reviewable,
    "heard_waits": heard_waits,
    "unused_answer": unused_answer,
    "moot_question": moot_question,
    "unmet_sign_off": unmet_sign_off,
    "unproven": unproven,
    "owed_criteria": owed_criteria,
    "past_deadline": past_deadline,
    "finished_merge": finished_merge,
    "finished_unmerged": finished_unmerged,
    "closed_pulls": closed_pulls,
    "ready_pulls": ready_pulls,
    "failing_pulls": failing_pulls,
    "draft_pulls": draft_pulls,
    "conflicting_pulls": conflicting_pulls,
    "resumed_phase": resumed_phase,
    "stale_owner": stale_owner,
    "ended_session": ended_session,
    "dispatch_in": dispatch_in,
    "dispatch_held": dispatch_held,
    "open_session": open_session,
    "lost_session": lost_session,
    "lost_again": lost_again,
    "silent_session": silent_session,
    "idle_settle": idle_settle,
    "failed_start": failed_start,
    "board_start_failure": board_start_failure,
}
#: The keys of `FIELDS` that are members of the list `requests`.
REQUESTS = tuple(key for key in FIELDS if key.startswith("requests:"))
