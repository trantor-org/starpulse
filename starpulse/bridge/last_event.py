"""Whether an event subject's latest event already happened, and since when: what the task actor reads on a park.

It is read from the history rows, which commit with the event's own append; no table of events is kept.

A `job` machine reports a recurring job's runs: `SUCCEEDED` or `FAILED` keyed by the job as its run, and, before the
first ends, `DECLARED` keyed `<job>:declared`. A park is refused on a job that has posted neither, or on another event,
and on an alert or a deploy component that has posted no event."""

from sqlalchemy import Engine, func, select

from starpulse.bridge.subjects import token
from starpulse.event_log.incident_scope import wait_key
from starpulse.event_log.machine_refs import id_of
from starpulse.event_log.tables import machine_events

#: The entities whose runs index their events (`alert.<rule>`, `deploy.<component>`, `job.<job>`), so the latest one is
#: a lookup.
LAST_READABLE = frozenset({"alert", "deploy", "job"})
_JOB_ENDS = ("succeeded", "failed")


def readable(subject: str) -> bool:
    """Whether `subject` is `starpulse.<board>.<entity>.<id>.<event>` of an entity whose latest event can be read."""
    parts = subject.split(".")
    return len(parts) == 5 and parts[0] == "starpulse" and parts[2] in LAST_READABLE and all(parts)


def _stored_run(engine: Engine, entity: str, run: str) -> str:
    """The run `entity` recorded that a subject spells `run`, newest first; the events store the name untokenized."""
    c = machine_events.c
    newest = (
        select(c.run)
        .where(c.machine_id == id_of(entity), c.run.is_not(None))
        .group_by(c.run)
        .order_by(func.max(c.seq).desc())
    )
    with engine.connect() as db:
        sought = wait_key(f"starpulse._.{entity}.{run}._")
        return next(
            (
                name
                for name in db.execute(newest).scalars()
                if wait_key(f"starpulse._.{entity}.{token(name)}._") == sought
            ),
            run,
        )


def _stored(engine: Engine, entity: str, run: str) -> tuple[str, str | None, float] | None:
    c = machine_events.c
    newest = (
        select(c.event, c.sha, c.occurred_at)
        .where(c.machine_id == id_of(entity), c.run == run)
        .order_by(c.seq.desc())
        .limit(1)
    )
    with engine.connect() as db:
        row = db.execute(newest).first()
    return (row.event, row.sha, row.occurred_at.timestamp()) if row else None


def _last(engine: Engine, subject: str, since: float) -> tuple[str | None, str | None]:
    """The event and build of the latest event of `subject`'s run when it is the subject's own and was recorded at or
    after `since` (epoch seconds), else `(None, None)`."""
    if not readable(subject):
        return None, None
    _, _, entity, run, event = subject.split(".")
    last = _stored(engine, entity, _stored_run(engine, entity, run))
    if last is None or last[2] < since or token(last[0].removeprefix("PR_").lower()) != event:
        return None, None
    return last[0], last[1]


def never_fires(engine: Engine, subject: str) -> str | None:
    """Why a wait on the readable `subject` may never release: its alert, deploy or job has posted no event, or no job
    run ends with its event."""
    _, _, entity, run, event = subject.split(".")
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
