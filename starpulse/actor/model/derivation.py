"""The task actor's fact functions: a pure derivation over the lane checks, reading and writing through `TaskFacts`.

A fact function answers `(proof, comment)` when the fact holds for a task, else None. It imports nothing that does I/O:
every read of the board, the pull request store, the holder probe or the actor's own memory is a `TaskFacts` read,
and every effect (a hold comment, the unsettled flag, the pin and held sets) a `TaskFacts` command, so the actor's
adapter alone touches the world (ADR Every Task State Re-Derives on One Trigger Set Through the Task Actor).
"""

from collections.abc import Callable, Collection, Mapping, Sequence
from datetime import UTC, datetime
from typing import Any, Protocol

from starpulse.board.model import criteria
from starpulse.board.model.acceptance import open_criteria as unresolved
from starpulse.board.model.acceptance import resolved
from starpulse.board.model.markdown import (
    DEPENDENCY_REMOVED,
    REOPEN_CLEARED,
    attention_reason,
)
from starpulse.board.model.rollup import checks_verdict
from starpulse.board.model.seam import HELD, MERGE_EVIDENCE, LaneRequest
from starpulse.contracts.operator_ask import parse, render

#: The question that ends the `## Needs attention` reason of a task the actor moves there on a pull request fact.
ATTENTION_QUESTION = "Fix it on the task branch and redeliver, or rescope?"
#: The options and ask of every actor park that gives no question of its own: the no-progress escalation among them.
DEFAULT_OPTIONS = ("resume it by hand", "rescope the task")
DEFAULT_ASK = "Which?"
DELIVERS_LINK_ASK = "Re-run deliver from its worktree to link the pull request, then resume it. Which?"
DEFAULT_QUESTION = f"Options: {'; '.join(DEFAULT_OPTIONS)}. {DEFAULT_ASK}"
#: How the blocker of an idle escalation's ask opens: the actor's own stall, which only that escalation writes.
SPENT_NUDGE = "it settled idle again after its one nudge"
DONE_HELD = "Held from Done:"
#: The opening of the comment the actor writes as it pins a dispatched session.
DISPATCHED_NOTE = "Dispatched:"
#: The opening of the comment that answers an archive request whose pull request merged.
ARCHIVE_DROPPED = "Archive request dropped:"
#: The opening of the comment that answers a landed-elsewhere request that closes nothing.
LANDED_REFUSED = "Landed-elsewhere request refused:"
#: The opening of the comment the actor makes as it moves an answered task on.
ANSWERED_NOTE = "Answered:"
#: The notes the actor writes itself, which a read of the newest comment (`_opens`) passes over.
_NOTES = (DONE_HELD, ANSWERED_NOTE, DEPENDENCY_REMOVED)
#: The opening of the reason the task actor gives a task it parks on a failed step, a refused write or an illegal move.
FAULT = "Task actor fault:"
#: The line under that reason: how the operator leaves Needs attention once the cause is fixed.
FAULT_NEXT = "Fix the cause, then move the task back to In Progress; the actor does not retry it."
#: Why an open pull request is held from Review: the task has a criterion it still owes.
OPEN_CRITERIA_HOLD = "has open criteria"
#: The opening of the criterion a UI task carries for the operator's render approval, which the merge checks.
RENDER_APPROVAL = "Operator approved the render:"
#: The pull request states that end a pull request.
TERMINAL = ("MERGED", "CLOSED")
#: A Waiting task's service level expectation: seconds from entering Waiting, or past its latest `expect_by`.
DAY_S = 86_400.0
SLE_DAYS, GRACE_DAYS = 7, 2

Agent = dict[str, Any]
Held = tuple[Any, str] | None


class Roles(Protocol):
    """The lanes of the board's machine a fact names by role."""

    working: str
    review: str
    attention: str
    final: str | None


class TaskFacts(Protocol):
    """What a fact function reads and commands: the actor's adapter implements it over the live feed, store and probes."""

    @property
    def roles(self) -> Roles: ...
    @property
    def board_repo(self) -> str: ...

    def now(self) -> float: ...
    def record(self, url: str) -> dict[str, Any] | None: ...
    def head_pushed_at(self, url: str) -> float: ...
    def citers(self, repo: str, number: int) -> Collection[str]: ...
    def delivered(self, name: str) -> Sequence[str]: ...
    def own_prs(self, agent: Agent) -> list[str]: ...
    def landed(self, record: dict[str, Any]) -> bool: ...
    def memory(self, name: str) -> Mapping[str, Any]: ...
    def comments(self, agent: Agent) -> list[str] | None: ...
    def request(self, agent: Agent) -> LaneRequest | None: ...
    def dependency_needs(self, name: str) -> Sequence[str]: ...
    def unfinished(self, name: str) -> tuple[str, ...]: ...
    def started(self, name: str) -> bool: ...
    def alive(self, name: str) -> bool | None: ...
    def owns_failure(self, name: str) -> bool: ...
    def settling(self, name: str) -> bool: ...
    def main_green(self) -> str | None: ...
    def is_open(self, name: str) -> bool: ...
    def is_done(self, name: str) -> bool: ...
    def is_archived(self, name: str) -> bool: ...
    def task(self, name: str) -> dict[str, Any] | None: ...
    def open_dependencies(self) -> list[dict[str, Any]]: ...
    @property
    def delivery_phase(self) -> str | None: ...
    def machine_task(self, phase: str, name: str) -> dict[str, Any] | None: ...

    def delivery_begun(self, name: str) -> bool: ...

    def holder_gone(self, name: str) -> bool: ...
    def phases(self) -> list[str]: ...
    def sequence(self, agent: Agent) -> Sequence[str]: ...
    def waiting_on(self, agent: Agent) -> str | None: ...
    def heard(self, name: str) -> Sequence[str]: ...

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
    """The dependencies that can never finish, each with why: one the board holds in no store, or one archived
    without leaving the task's dependencies while another open dependency or Start Criteria still gate it."""
    gated = bool(unmet(facts, agent) or criteria.waits(agent["start_criteria"]))
    absent = missing(facts, agent)
    return {
        name: f"{name} is not on the board" if name in absent else f"{name} is archived and never reaches Done"
        for name in agent["dependencies"]
        if name in absent or (gated and facts.is_archived(name) and not facts.is_done(name))
    }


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
        and record["mergedAt"]
        and (at := epoch(record["mergedAt"])) is not None
    )
    return max(merges, key=lambda merge: merge[0], default=None)


def owed(agent: Agent) -> list[tuple[int, str]]:
    """The criteria the task still owes, each as its number and text: neither checked nor struck through, and no render
    approval, which the merge checks."""
    return [(n, text) for n, text in unresolved(agent.get("criteria", ())) if RENDER_APPROVAL not in text]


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


def why_unready(record: dict[str, Any], held: bool, stale: bool = False) -> list[str]:
    """The conditions that keep a pull request record from being ready: draft, conflicting, a mergeability GitHub has not
    settled, checks that are not passed, a criterion the task still owes, or a head not pushed since the pushback."""
    verdict = checks_verdict(
        record["state"], record["checks"], record["headRefOid"], record["rollup"], record["requiredChecks"]
    )
    return [
        reason
        for reason, holds in (
            ("draft", record["isDraft"]),
            ("conflicting", record["mergeable"] == "CONFLICTING"),
            ("mergeability not settled", record["mergeable"] not in ("MERGEABLE", "CONFLICTING")),
            (f"checks {verdict}", verdict != "pass"),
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
        if record["state"] == "MERGED" and not record["mergedAt"]:
            return None  # merged on an event's word alone: the next read of GitHub settles it
        link = f"PR #{record['number']}" if record["repo"] == facts.board_repo else url
        if record["state"] == "MERGED" and not facts.landed(record):
            # merged into an integration branch not yet on main: the work is not delivered
            facts.note_hold(agent, (f"{link} merged into {record['baseRefName']}, not main",), DONE_HELD)
            return None
        part = f"{record['repo']}#{record['number']} {record['state'].lower()}"
        if record["mergeSha"]:
            part += f" as {record['mergeSha']}"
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
    """Whether a reopened task's earlier merge is the delivery again: its newest comment (the actor's notes aside) opens
    `REOPEN_CLEARED`, the reopening check's word that its failure cleared, or the holder's session settles on a final
    summary recorded since the task entered the working lane, the holder finding nothing to fix. The merge alone is no
    proof, and the holder's summary alone none while it may still be at work."""
    if _opens(REOPEN_CLEARED)(facts, agent) is not None:
        return True
    summary = (agent.get("final_summary") or "").strip()
    return facts.settling(agent["id"]) and summary not in ("", facts.memory(agent["id"]).get("floor_summary") or "")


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


def pr_merged(facts: TaskFacts, agent: Agent) -> tuple[str, str] | None:
    """The merge evidence when every pull request the task cites has ended and at least one merged, else None: a
    delivery closed unmerged is no proof of the work. A closed one beside a merged one stays cited for the audit
    trail and is named closed in the evidence, which the board's proof guard asks to name every cited one. A Needs
    attention task with work unfinished stays asked: its merge closes it only once nothing is left."""
    terminal = pr_terminal(facts, agent)
    records = [facts.record(url) for url in proof_prs(facts, agent)]
    merged = any(record and record["state"] == "MERGED" for record in records)
    if not (terminal and merged) or (agent["state"] == facts.roles.attention and facts.unfinished(agent["id"])):
        return None
    return terminal


def closed_unmerged(facts: TaskFacts, agent: Agent) -> tuple[str, str] | None:
    """The closed pull requests and the question when every pull request the task cites has ended and none merged:
    its delivery is gone, and the operator picks a redelivery or the archive."""
    terminal = pr_terminal(facts, agent)
    records = [facts.record(url) for url in proof_prs(facts, agent)]
    if not terminal or any(not record or record["state"] != "CLOSED" for record in records):
        return None
    return terminal[0], attention_reason(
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


def pr_closed_unmerged(facts: TaskFacts, agent: Agent) -> tuple[str, str] | None:
    """`closed_unmerged`, the operator's ask, unless the task's pull requests were `superseded` outside Review: it
    then keeps its lane and moves on its dependencies and open criteria."""
    closed = closed_unmerged(facts, agent)
    if closed is None or (agent["state"] != facts.roles.review and superseded(facts, agent)):
        return None
    return closed


def answer_to(agent: Agent, ask: str) -> dict[str, Any] | None:
    """The operator's answer to `ask`, a Needs attention reason, else None."""
    return criteria.answer_of(agent["start_criteria"], render(parsed)) if (parsed := parse(ask)) else None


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


def pr_merged_unfinished(facts: TaskFacts, agent: Agent) -> tuple[str, str] | None:
    """The merge evidence and what is left when the task's pull requests merged and the board reports work
    unfinished, else None, as the Needs attention reason naming its cause bug. A read that fails reports its
    error: the task is asked about, never closed."""
    merged = pr_merged(facts, agent)
    if merged is None or not (left := facts.unfinished(agent["id"])):
        return None
    proof, comment = merged
    return (proof, left), attention_reason(
        f"{comment} Unfinished: {'; '.join(left)} (cause bug TASK-15922)",
        "its pull request merged with work left",
        ("deliver the rest in a new session", "rescope the task"),
        "Which?",
    )


def criteria_checked(facts: TaskFacts, agent: Agent) -> tuple[int, str] | None:
    """The criteria count when every criterion is checked or struck and the task ships no pull request: its phase
    sequence has no `deliver`, or its delivery never began (no change to ship) and its holder's session settled, or ended
    in Needs attention. A settle in Needs attention closes nothing while the task asks the operator (`operator_asked`).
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
        or (record["state"] not in TERMINAL and (ships_pr or not record.get("isDraft")))
        for url in facts.own_prs(agent)
    ):
        # a pull request it cites that has not ended is not shipped nothing; a no-deliver task's open draft is a
        # handed-off one a follow-up task delivers
        return None
    if not ticks and (facts.own_prs(agent) or not (agent.get("final_summary") or "").strip()):
        return None
    if not facts.own_prs(agent) and (left := facts.unfinished(agent["id"])):
        facts.note_hold(agent, tuple(left), DONE_HELD)  # an undelivered change is delivered first, never closed
        return None
    if ships_pr and ticks:
        # a final summary can precede the push: only a settled or ended session that never began its delivery shipped nothing
        if facts.delivery_begun(agent["id"]) or not (agent.get("final_summary") or "").strip():
            return None
        parked = agent["state"] == facts.roles.attention
        settled = facts.settling(agent["id"]) and not (parked and operator_asked(agent))
        if not (settled or (parked and facts.holder_gone(agent["id"]))):
            return None
    shown = f"Every criterion is checked ({len(ticks)})" if ticks else "The task has no criteria"
    return len(ticks), f"{shown} and the task ships no pull request."


def question(agent: Agent) -> str:
    """The question a task's stored ask puts to the operator, empty with none."""
    return render(ask) if (ask := agent.get("ask")) else ""


def idle_escalated(agent: Agent) -> bool:
    """Whether the task's stored ask is the actor's own, filed for a holder still idle after its one nudge: a wait
    replaces it with no operator answer, as it never replaces an ask a session or the operator raised."""
    ask = agent.get("ask")
    return bool(ask) and ask["blocker"].startswith(SPENT_NUDGE)


def operator_asked(agent: Agent) -> bool:
    """Whether the task's stored ask puts a question to the operator that finished work does not settle: any ask but
    one ending in the actor's own failing-checks (`ATTENTION_QUESTION`) or no-progress (`DEFAULT_QUESTION`) question."""
    reason = question(agent)
    return bool(reason) and not reason.endswith((ATTENTION_QUESTION, DEFAULT_QUESTION))


def pr_ready(facts: TaskFacts, agent: Agent) -> tuple[str, str] | None:
    """The ready or merged pull requests when the task cites one and no open one of them is unready, else None; a
    closed pull request is no delivery and holds nothing. A task with a criterion it still owes
    (`owed`) stays put until it is checked or struck through. After a pushback needing a commit, an open pull request is ready only on a
    head pushed after it: work checked but never pushed is not on it. An open pull request is ready only when it does not conflict with its base and the rollup of
    its current head says every required check passed (`checks_verdict`): a required check not posted is not green,
    a push re-arms the gate, and a repository whose ruleset requires none rolls up passed as soon as the pull
    request is not a draft. A task in Needs attention whose stored ask stays there, answered or not (the
    answer's resume moves it to In Progress, and a bounce to Review would race it),
    unless its ask ends in the actor's own failing-checks (`ATTENTION_QUESTION`) or default (`DEFAULT_QUESTION`, the no-progress escalation's) question: a ready delivered pull request settles it."""
    if agent["state"] == facts.roles.attention and operator_asked(agent):
        return None
    parts = []
    held, stale = bool(owed(agent)), unpushed(facts, agent)
    # In the working lane a PR merged before the work floor is shipped work (a post-merge send back).
    floor = work_floor(facts, agent) if agent["state"] == facts.roles.working else 0.0
    for url in facts.own_prs(agent):
        record = facts.record(url)
        if record is None:
            continue
        merged = record["state"] == "MERGED" and record["mergedAt"]
        if merged and (epoch(record["mergedAt"]) or 0.0) < floor:
            continue
        if merged:
            parts.append(f"{record['repo']}#{record['number']} merged")
        elif record["state"] == "OPEN":
            if why_unready(record, held, stale):
                return None  # Review waits for the last open pull request to go green
            parts.append(f"{record['repo']}#{record['number']} ready")
    if not parts:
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
            parts.append(f"{record['repo']}#{record['number']} at {record['headRefOid'][:12]}")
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
        lambda record: (
            checks_verdict(
                record["state"], record["checks"], record["headRefOid"], record["rollup"], record["requiredChecks"]
            )
            == "failing"
        ),
    )


def pr_failing(facts: TaskFacts, agent: Agent) -> tuple[str, str] | None:
    """The open pull requests whose required checks failed, with the question the task's reason ends in, else None."""
    failing = pr_checks_failed(facts, agent)
    return failing and (
        failing[0],
        attention_reason(
            failing[1],
            "its required checks fail on the pull request head",
            ("fix it on the task branch and redeliver", "rescope the task"),
            ATTENTION_QUESTION,
        ),
    )


def pr_draft(facts: TaskFacts, agent: Agent) -> tuple[str, str] | None:
    """The open pull requests that are drafts, else None."""
    return open_pulls(facts, agent, "Pull request is a draft", lambda record: record["isDraft"])


def pr_conflicting(facts: TaskFacts, agent: Agent) -> tuple[str, str] | None:
    """The open pull requests that conflict with their base, else None."""
    return open_pulls(
        facts, agent, "Pull request conflicts with its base", lambda record: record["mergeable"] == "CONFLICTING"
    )


def phase_resumed(facts: TaskFacts, agent: Agent) -> Held:
    """The time and comment of the newest step of a phase in `[sequences]` the task's session took after the task
    entered its lane: the session going back to work is the event that sends the task back."""
    if review_unchanged(facts, agent):
        return None
    since = entered(agent)
    steps = [
        (at, phase)
        for phase in facts.phases()
        if (placed := facts.machine_task(phase, agent["id"]))
        and (at := resumed_at(phase, placed, since, facts.delivery_phase)) is not None
    ]
    if not steps:
        return None
    at, phase = max(steps)
    return at, f"Its session resumed the {phase} phase. Sent back to In Progress."


def review_unchanged(facts: TaskFacts, agent: Agent) -> bool:
    """Whether every own pull request is open, ready and at the head the task entered Review with: a session resuming
    a phase on it changes nothing a reviewer sees, so it stays in Review until a push gives it a new head."""
    seen = facts.memory(agent["id"]).get("reviewed") or {}
    urls = facts.own_prs(agent)
    return (
        bool(urls)
        and unready(facts, agent) is None
        and all(
            (record := facts.record(url)) and record["state"] == "OPEN" and seen.get(url) == record["headRefOid"]
            for url in urls
        )
    )


def resumed_at(phase: str, placed: dict[str, Any], entered: float, delivery: str | None) -> float | None:
    # A delivery run that began before the task entered its lane is the holder finishing the run that put it there,
    # so its steps never count: a run ends with its `DELIVER_FINISHED`, and only one that begins after `entered` is
    # work resuming.
    if phase != delivery:
        return placed["active"] if placed["active"] > entered else None
    began: float | None = None
    newest = None
    for step in placed["trail"]:
        began = step["at"] if began is None else began
        if began > entered:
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


def _opens(marker: str) -> Callable[[TaskFacts, Agent], Held]:
    """The fact that the task's newest comment, the actor's own notes aside, opens with `marker`: the comment and its words."""

    def opens(facts: TaskFacts, agent: Agent) -> Held:
        if (texts := facts.comments(agent)) is None:
            facts.unsettled()
            return None
        newest = next((text.strip() for text in reversed(texts) if not text.startswith(_NOTES)), "")
        return (newest, newest.removeprefix(marker).strip()) if newest.startswith(marker) else None

    return opens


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
    elif record["state"] != "MERGED" or not record["mergedAt"]:
        why = "it has not merged"
    elif not facts.landed(record):
        why = f"it merged into {record['baseRefName']}, not the default branch"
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
        f"{record['mergeSha']}, and every criterion is checked."
    )


def archive_requested(facts: TaskFacts, agent: Agent) -> Held:
    """The task's pending archive request, else at its session's settle the answer that chose archive to the
    closed-unmerged ask, so the choice archives whether or not the session wrote the request. An open own pull request
    does not hold it: the `archived` hook closes the pull request. A merged one drops it (`archive_dropped`)."""
    if held := _archive_comment(facts, agent):
        if (states := _own_pull_states(facts, agent)) is None:
            facts.unsettled()
            return None
        return None if "MERGED" in states else held
    if not facts.settling(agent["id"]):
        return None
    if (closed := closed_unmerged(facts, agent)) is None:
        return None
    answer = answer_to(agent, closed[1])
    return (f"archive:{answer['evidence']}", answer["evidence"]) if answer and answer["choice"] == "archive" else None


freeze_requested = _requested("freeze")
unfreeze_requested = _requested("unfreeze")


def requested_lane(facts: TaskFacts, agent: Agent) -> str:
    """The lane the task's pending move request names."""
    request = facts.request(agent)
    return request.lane if request is not None else ""


def move_requested(facts: TaskFacts, agent: Agent) -> Held:
    """The operator's pending move request: the request, and the words it gives, which the move records (a request with
    none is recorded as made at the operator's request)."""
    held = _requested("move")(facts, agent)
    if held is None:
        return None
    return held[0], held[1] or f"Moved to {requested_lane(facts, agent)} at the operator's request."


def deps_done(facts: TaskFacts, agent: Agent) -> Held:
    """The dependencies once every one is done and merged, an empty tuple when the task has none, and no Start
    Criteria gate it."""
    dependencies = tuple(agent["dependencies"])
    facts.pin_held(agent["id"], False)
    if unmet(facts, agent) or criteria.waits(agent["start_criteria"]):
        return None
    if waiting := facts.waiting_on(agent):
        facts.pin_held(agent["id"], True)
        facts.note_hold(agent, (waiting,))
        return None
    comment = "Every dependency has merged."
    if ahead := early(facts, agent):
        comment = f"Stale dependency {', '.join(ahead)}: it stays open for criteria this task does not need. {comment}"
    return dependencies, comment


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
    answer = criteria.answer_of(agent.get("start_criteria") or [])
    return None if answer is None else answer.get("evidence") or ""


def answer_session(agent: Agent) -> str:
    """The session whose turn the task's answer cites, empty with no answer or one recorded before sessions were kept."""
    answer = criteria.answer_of(agent["start_criteria"])
    return "" if answer is None else answer.get("session") or ""


def answer_recorded(facts: TaskFacts, agent: Agent) -> Held:
    """The answer a Needs attention task carries (`answer_key`), which a follow-up ask replaces. An answer the task
    already left the lane with moves nothing again, though a met criterion outlives the move."""
    section = answer_key(agent)
    if section is None or facts.memory(agent["id"]).get("spent_answer") == section:
        return None
    return section, f"{ANSWERED_NOTE} the question carries an answer."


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
    """When the task's service level expectation ends, in epoch seconds, and what it is counted from; None while the
    task is exempt (gated only on dependencies, each still In Progress or Review) or has no entry time.
    The SLE is the latest `expect_by` plus two days, else seven days from entering the lane."""
    if not (since := entered(agent)):
        return None
    if not criteria.waits(agent["start_criteria"]) and moving(facts, agent):
        return None
    dates = [stamp for stamp in map(epoch, criteria.expect_dates(agent["start_criteria"])) if stamp]
    if dates:
        return max(dates) + GRACE_DAYS * DAY_S, f"expect_by {stamp(max(dates))} plus {GRACE_DAYS} days"
    return since + SLE_DAYS * DAY_S, f"{SLE_DAYS} days from entering Waiting"


def moving(facts: TaskFacts, agent: Agent) -> bool:
    """Whether the task has open dependencies and each is In Progress or Review: work is under way on its gate."""
    roles = facts.roles
    open_ = [dependency for dependency in agent["dependencies"] if not cleared(facts, dependency)]
    return bool(open_) and all(
        (facts.task(dependency) or {}).get("state") in (roles.working, roles.review) for dependency in open_
    )


def overdue(facts: TaskFacts, agent: Agent) -> Held:
    """The deadline and the Needs attention question naming what gates the task, when it is past its service level
    expectation; None when nothing gates it, as `deps_done` releases it."""
    due = deadline(facts, agent)
    now = facts.now()
    if not due or due[0] > now:
        return None
    gate = [*unmet(facts, agent), *(each["id"] for each in criteria.waits(agent["start_criteria"]))]
    if not gate:
        if not (pinned := facts.waiting_on(agent)):
            return None
        gate = [pinned]
    days = int((now - entered(agent)) // DAY_S)
    return due[0], attention_reason(
        f"Waiting {days} days, past its service level expectation ({due[1]})",
        f"it is still gated on {', '.join(gate)}",
        ("release it", "re-park it on a new wait", "close it"),
        "Release it, re-park it on a new wait, or close it?",
    )


def criteria_met(facts: TaskFacts, agent: Agent) -> Held:
    """The subjects heard when an event the task is parked on arrived and no dependency is open, which would hold it back."""
    heard = sorted(facts.heard(agent["id"]))
    if not heard or unmet(facts, agent):
        return None
    return tuple(heard), f"Event {', '.join(heard)} arrived."


def deps_unresolved(facts: TaskFacts, agent: Agent) -> Held:
    """The dependencies that are not done, when there are any. A task `pr_closed_unmerged` asks about is held by that
    ask instead until an answer to it keeps the task open: waiting on a dependency would move it back out of Needs
    attention, or out of reach of the settle that archives or closes it."""
    open_ = unmet(facts, agent)
    if not open_ or ((closed := pr_closed_unmerged(facts, agent)) and not _keeps_open(agent, closed[1])):
        return None
    return open_, f"Not done: {', '.join(open_)}."


def _keeps_open(agent: Agent, ask: str) -> bool:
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
    """Whether every criterion `numbers` names (1-based) of `dependency` is checked."""
    ticks = tuple(criterion["checked"] for criterion in (facts.task(dependency) or {}).get("criteria", ()))
    return all(0 < number <= len(ticks) and ticks[number - 1] for number in numbers)


def stale(facts: TaskFacts, agent: Agent) -> dict[str, list[str]]:
    """The record changes that drop the early dependencies and their needs, none when there are none."""
    needs = facts.dependency_needs(agent["id"])
    if not (ahead := early(facts, agent, needs)):
        return {}
    return {
        "dependencies": [dependency for dependency in agent["dependencies"] if dependency not in ahead],
        "dependencyNeeds": [need for need in needs if need_of(need)[0] not in ahead],
    }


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
}
