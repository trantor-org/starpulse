"""Whether an event subject's latest event already happened, and since when: what the task actor reads on a park.

It is read from the history rows, which commit with the event's own append; no table of events is kept.

A `pr` subject is read from the pull store's row (`pr.<n>.merged`, `pr.<n>.checks.<passed|failing|pending>`), which the `pull-request`
and `pr-checks` events keep current; it is a standing state, so a wait on it ignores `since`.

A `job` machine reports a recurring job's runs: `SUCCEEDED` or `FAILED` keyed by the job as its run, and, before the
first ends, `DECLARED` keyed `<job>:declared`. A park is refused on a job that has posted neither, or on another event,
and on an alert or a deploy component that has posted no event."""

from functools import cache

from sqlalchemy import Engine, select

from starpulse.bridge.subjects.naming import token
from starpulse.event_log.machines.machine_refs import id_of
from starpulse.event_log.schema.tables import machine_events, pull_requests
from starpulse.event_log.tasks.incident_scope import wait_key

#: The entities whose runs index their events (`alert.<rule>`, `deploy.<component>`, `job.<job>`), so the latest one is
#: a lookup, and the pull requests (`pr.<n>`), which the pull store's rows answer.
LAST_READABLE = frozenset({"alert", "deploy", "job", "pr"})
_JOB_ENDS = ("succeeded", "failed")
_PULL_EVENTS = ("merged", *(f"checks.{state}" for state in ("passed", "failing", "pending")))


def readable(subject: str) -> bool:
    """Whether `subject` is `starpulse.<board>.<entity>.<id>.<event>` of an entity whose latest event can be read, or
    a pull request's `starpulse.<board>.pr.<n>.checks.<state>`."""
    parts = subject.split(".")
    if len(parts) not in (5, 6) or parts[0] != "starpulse" or parts[2] not in LAST_READABLE or not all(parts):
        return False
    if parts[2] != "pr":
        return len(parts) == 5
    return parts[3].isdecimal() and (len(parts) == 5 or parts[4] == "checks")


def _parts(subject: str) -> tuple[str, str, str]:
    """The entity, id and event of a readable `subject`; a pull request's `checks.<state>` is one event."""
    _, _, entity, run, *event = subject.split(".")
    return entity, run, ".".join(event)


def _pull(engine: Engine, number: str) -> tuple[str, str | None] | None:
    """The state and the checks event (`passed`, `failing`, `pending` or `none`) of pull request `number` as the pull store
    last read it, None when it holds none, or when two repositories hold one of that number: a subject names no repository,
    so no row is the one it means. The checks are its verdict record's, a draft's its `draft_checks`: `pending` for a pull
    request no event has judged."""
    c = pull_requests.c
    if len(number) > 18:  # past what an integer column binds, so no row holds it
        return None
    with engine.connect() as db:  # (repo, number) is unique, so a second row is a second repository's
        rows = db.execute(select(c.state, c.verdict).where(c.number == int(number)).limit(2)).all()
    if len(rows) != 1:
        return None
    [row] = rows
    verdict = row.verdict or {}
    checks = verdict.get("draft_checks" if verdict.get("draft") else "checks", "pending")
    return row.state, "failing" if checks == "failed" else checks


def _stored_run(engine: Engine, entity: str, run: str) -> str:
    """The run `entity` recorded that a subject spells `run`, newest first; the events store the name untokenized.
    Events are walked newest first off the machine's time index, which ends at the run's latest one; only a run that
    never reported is looked for in all of them, each name compared once."""
    c = machine_events.c
    newest = select(c.run).where(c.machine_id == id_of(entity), c.run.is_not(None)).order_by(c.occurred_on.desc())
    sought = wait_key(f"starpulse._.{entity}.{run}._")
    spelled = cache(lambda name: wait_key(f"starpulse._.{entity}.{token(name)}._") == sought)
    with engine.connect() as db:
        return next(filter(spelled, db.execute(newest).scalars()), run)


def _stored(engine: Engine, entity: str, run: str) -> tuple[str, str | None, float] | None:
    c = machine_events.c
    newest = (
        select(c.event, c.sha, c.occurred_on)
        .where(c.machine_id == id_of(entity), c.run == run)
        .order_by(c.seq.desc())
        .limit(1)
    )
    with engine.connect() as db:
        row = db.execute(newest).first()
    return (row.event, row.sha, row.occurred_on.timestamp()) if row else None


def _last(engine: Engine, subject: str, since: float) -> tuple[str | None, str | None]:
    """The event and build of the latest event of `subject`'s run when it is the subject's own and was recorded at or
    after `since` (epoch seconds), else `(None, None)`."""
    if not readable(subject):
        return None, None
    entity, run, event = _parts(subject)
    if entity == "pr":
        found = _pull(engine, run)
        merged, checks = found or (None, None)
        met = merged == "MERGED" if event == "merged" else checks == event.removeprefix("checks.")
        return (event, None) if met else (None, None)
    last = _stored(engine, entity, _stored_run(engine, entity, run))
    if last is None or last[2] < since or token(last[0].removeprefix("PR_").lower()) != event:
        return None, None
    return last[0], last[1]


def never_fires(engine: Engine, subject: str) -> str | None:
    """Why a wait on the readable `subject` may never release: its alert, deploy or job has posted no event, no job run
    ends with its event, or its pull request is not in the pull store or publishes no such event."""
    entity, run, event = _parts(subject)
    if entity == "pr":
        if event not in _PULL_EVENTS:
            return f"pull request {run} publishes merged and checks.<passed|failing|pending>, so {subject} never fires"
        if _pull(engine, run) is None:
            return f"pull request {run} is not in the pull store, or two repositories hold one, so {subject} may never fire"
        return None
    if entity != "job":
        if _stored(engine, entity, _stored_run(engine, entity, run)):
            return None
        return (
            f"{entity} {run} has recorded no event, so {subject} may never fire; wait on a subject that has fired, "
            "or on a task with `--until-task TASK-N`"
        )
    if event not in _JOB_ENDS:
        return f"job {run} ends {' or '.join(_JOB_ENDS)}, so {subject} never fires"
    reported = (run, token(f"{run}:declared"))
    if any(_stored(engine, entity, _stored_run(engine, entity, each)) for each in reported):
        return None
    return f"job {run} has announced nothing, so {subject} never fires; a job reports its runs once it declares it does"


def last_event_is(engine: Engine, subject: str, since: float = 0.0) -> bool:
    """Whether the latest event of `subject`'s run, as the bridge names it, is the subject's own and was recorded at or
    after `since` (epoch seconds)."""
    return _last(engine, subject, since)[0] is not None


def last_event_sha(engine: Engine, subject: str) -> str | None:
    """The build the latest event of `subject`'s run named, when that event is the subject's own; None when it is
    not, or named none (an event recorded before the column existed)."""
    return _last(engine, subject, 0.0)[1]
