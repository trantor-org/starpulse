"""`starpulse convert-history`: the one-time conversion of the history the store held before Trajectories.

    starpulse convert-history --config starpulse.toml --spend-from EPOCH --counted-from EPOCH

Only the board's machines and the lane path convert: the harness, CI and pull-request machines keep their rows as they are.
Every task the board or the retired list knows gets its path back: rows missing from the store are read from the event
log archive, each point gets the state its event left the task in and the machine version active when it happened, and
each state the task left becomes a reconstructed Stay. A Stay entered before the session folds start (`--spend-from`) has
unknown spend, never zero; a later one sums the Model steps the spend folds hold in its span. Each session's steps
fold give its Traces, the moves before the live daily report counted (`--counted-from`) give its earlier rows, and each pull request the
PR store holds becomes the link of each task its title or branch names: the branch's task `delivers` it, the others
`cites` it. Every write is idempotent, so a second run changes nothing. A task with no event anywhere is counted under
`no_history` and gets no path. The run prints one JSON line of counts. Stop `serve` first for a run on the live store.
"""

import argparse
import gzip
import json
import re
import sys
import time
from bisect import bisect_left
from collections import Counter, defaultdict
from collections.abc import Iterator, Mapping, Sequence
from itertools import groupby
from pathlib import Path
from typing import Any

from sqlalchemy import Connection, Engine, bindparam, column, func, select, table, update
from sqlalchemy.dialects import sqlite

from starpulse.board.adapters.native_scan import native_keys
from starpulse.board.adapters.task_links import DeliveredElsewhere, TaskLinks
from starpulse.contracts.task_keys import TaskKeys
from starpulse.event_log import events as machine_stream
from starpulse.event_log import lane_events
from starpulse.event_log.lane_import import Change
from starpulse.event_log.readmodel.read_model import ReadModel
from starpulse.event_log.store.machine_registry import versions
from starpulse.event_log.tables import (
    daily_report,
    machine_events,
    pull_requests,
    retired_tasks,
    settings,
    signal_folds,
    stays,
    task_links,
    traces,
)
from starpulse.flow_metrics.adapters.outbound import stays as stay_spend
from starpulse.flow_metrics.adapters.outbound.daily_report import day_of
from starpulse.flow_metrics.adapters.outbound.history import HistoryStore, machine_row, machine_steps
from starpulse.flow_metrics.model.traces import cases_of, cluster_key
from starpulse.harness_telemetry.model.harness import SESSION_MACHINES
from starpulse.pulls.model.ci import CI_MACHINES
from starpulse.runtime.assembly import declared, history_store
from starpulse.runtime.config import ConfigError, discover, load

__all__ = ["convert", "main"]

REQUESTED_BY = "conversion:history"
#: The settings key that marks the daily report's earlier rows as written, so a second run adds no count.
_COUNTED = "history_conversion.daily_report"
_BATCH = 5000
_UUID_LENGTH = 36
#: The machine the lane path is recorded under, as the live recorder names it.
_LANE = "board"
_WORD = re.compile(r"[\w-]+(?:\.[\w-]+)*")
_lanes = table(
    "starpulse_lane_changes",
    column("id"), column("task_uuid"), column("new_status"), column("observed_at"), column("machine_version"),
)  # fmt: skip


class _Names:
    """Each task name's UUID: the board's task by id, by its key's spelling or an alias, else the retired task's."""

    def __init__(self, read: ReadModel, keys: TaskKeys, retired: Mapping[str, str]) -> None:
        self._read, self._keys, self._retired, self._held = read, keys, retired, {}

    def __call__(self, name: str | None) -> str | None:
        if not name:
            return None
        if name not in self._held:
            spelled = self._keys.canonical(name)
            row = self._read.task(name) or self._read.task(spelled)
            found = row["uuid"] if row else None
            self._held[name] = found or self._retired.get(name.lower()) or self._retired.get(spelled.lower())
        return self._held[name]


def convert(
    store: HistoryStore, machines: Mapping[str, dict], archive: Path, keys: TaskKeys, *, spend_from: float, counted_from: float
) -> dict[str, int]:
    """Convert the store's history once; the counts of what the run found and wrote. A Stay entered before `spend_from`,
    when the session folds start, has unknown spend; the moves before `counted_from`, the first the live daily report
    counted, are added to it."""
    started = time.monotonic()
    engine, read = store.engine, ReadModel(store.engine)
    with engine.connect() as db:
        retired = {task: uuid for uuid, task in db.execute(select(retired_tasks.c.uuid, retired_tasks.c.task))}
    report: dict[str, int] = {}
    with read.pinned():
        names = _Names(read, keys, {task.lower(): uuid for task, uuid in retired.items()})
        tasks = {uuid: task for task in read.titled() if (uuid := names(task))} | {uuid: task for task, uuid in retired.items()}
        report["tasks"] = len(tasks)
        report["uuids"] = _fill(engine, names)
        missing = set(tasks) - _pathed(engine)
        report["archived"] = _restore(store, archive, names, missing)
        report["uuids"] += _fill(engine, names)
        report["from_archive"] = len(missing & _pathed(engine))
        report["versions"] = _versions(engine, machines)
        report["states"] = _states(engine, machines)
        report["stays"], report["daily_report"] = _stays(engine, machines, names, spend_from, counted_from)
        report["traces"] = _traces(engine, names)
        report["links"] = _links(engine, keys, names)
    report["trajectories"] = len(set(tasks) & _pathed(engine))
    report["no_history"] = report["tasks"] - report["trajectories"]
    report["seconds"] = round(time.monotonic() - started)
    return report


def _pathed(engine: Engine) -> set[str]:
    with engine.connect() as db:
        held = set(db.execute(select(machine_events.c.task_uuid).distinct()).scalars())
        return held | set(db.execute(select(_lanes.c.task_uuid).distinct()).scalars())


def _fill(engine: Engine, names: _Names) -> int:
    """Replace the task key a row holds in `task_uuid`, for a task the store knew no UUID of when it wrote it, with its UUID."""
    filled = 0
    with engine.begin() as db:
        for rows in (machine_events, _lanes):
            held = db.execute(select(rows.c.task_uuid).distinct().where(func.length(rows.c.task_uuid) != _UUID_LENGTH)).scalars()
            bound = [{"key": key, "uuid": uuid} for key in list(held) if (uuid := names(key)) and uuid != key]
            if bound:
                named = update(rows).where(rows.c.task_uuid == bindparam("key")).values(task_uuid=bindparam("uuid"))
                filled += db.execute(named, bound).rowcount
    return filled


def _restore(store: HistoryStore, archive: Path, names: _Names, missing: set[str]) -> int:
    """Put back the archived lane changes and machine events of the tasks the store holds no row of."""
    lanes: list[Change] = []
    moves: list[dict[str, Any]] = []
    for record in _archived(archive) if missing else ():
        fields = record["fields"]
        uuid = names(fields.get("task"))
        if uuid not in missing:
            continue
        if record["stream"] == lane_events.STREAM:
            lanes.append(Change(record["event_id"], fields["task"], fields["lane"], float(fields["time"])))
        elif record["stream"] == machine_stream.STREAM and float(fields["time"]) >= machine_stream.EARLIEST_TIME:
            moves.append(machine_row(record["event_id"], fields) | {"task_uuid": uuid})
    restored = store.import_lanes(lanes) if lanes else 0
    with store.engine.begin() as db:
        for start in range(0, len(moves), _BATCH):
            restored += db.execute(sqlite.insert(machine_events).on_conflict_do_nothing(), moves[start : start + _BATCH]).rowcount
    return restored


def _archived(archive: Path) -> Iterator[dict[str, Any]]:
    for path in sorted(archive.glob("*.jsonl.gz")):
        with gzip.open(path, "rt") as day:
            for line in day:
                record = json.loads(line)
                if record["stream"] in (lane_events.STREAM, machine_stream.STREAM):
                    yield record


def _versions(engine: Engine, machines: Mapping[str, dict]) -> int:
    """Stamp each row with no machine version with the version of its machine created last at or before its time, the
    first version for a row older than the registry."""
    by_machine: dict[str, list[tuple[str, float]]] = defaultdict(list)
    stamped = 0
    with engine.begin() as db:
        for name, digest, created_at in versions(db):
            by_machine[_plain(name)].append((digest, created_at))
        held = [(_lanes, _lanes.c.observed_at, _LANE, None)]
        for machine in db.execute(select(machine_events.c.machine).where(machine_events.c.machine.in_(list(machines))).distinct()).scalars():
            held.append((machine_events, machine_events.c.occurred_at, machine, machine_events.c.machine == machine))
        for rows, at, machine, which in held:
            ranges = by_machine.get(_plain(machine), [])
            for n, (digest, created_at) in enumerate(ranges):
                bounds = [rows.c.machine_version.is_(None)] + ([which] if which is not None else [])
                bounds += [at >= created_at] if n else []
                bounds += [at < ranges[n + 1][1]] if n + 1 < len(ranges) else []
                stamped += db.execute(update(rows).where(*bounds).values(machine_version=digest)).rowcount
    return stamped


def _plain(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


def _key(row: Any) -> str | None:
    return row.task_uuid or row.run


def _states(engine: Engine, machines: Mapping[str, dict]) -> int:
    """Give each row of a drawn machine with no state the state its event left the task or run in."""
    c = machine_events.c
    query = select(c.id, c.machine, c.run, c.task_uuid, c.occurred_at, c.event, c.state).where(c.machine.in_(list(machines)))
    with engine.connect() as db:
        rows = db.execute(query.order_by(c.machine, func.coalesce(c.task_uuid, c.run), c.occurred_at, c.id)).all()
    placed: list[dict[str, Any]] = []
    for (machine, _), group in groupby(rows, key=lambda row: (row.machine, _key(row))):
        held = list(group)
        path, _ = machine_steps(machines[machine], [(row.occurred_at, row.event, row.state) for row in held])
        placed += [{"key": row.id, "state": point["state"]} for row, point in zip(held, path, strict=True) if row.state is None]
    with engine.begin() as db:
        if placed:
            db.execute(update(machine_events).where(c.id == bindparam("key")).values(state=bindparam("state")), placed)
    return len(placed)


def _stays(
    engine: Engine, machines: Mapping[str, dict], names: _Names, spend_from: float, counted_from: float
) -> tuple[int, int]:
    """Write a reconstructed Stay per state each task left, and count the moves before `counted_from` in the daily report
    once; how many Stays and daily rows were written."""
    c, s = machine_events.c, stays.c
    steps = _spent(engine, names)
    counts: Counter[tuple[str, str, str, str]] = Counter()
    seconds: Counter[tuple[str, str, str, str]] = Counter()
    with engine.connect() as db:
        held = {tuple(row) for row in db.execute(select(s.task_uuid, s.machine, s.entered_at))}
        moves = db.execute(
            select(c.machine, c.run, c.task_uuid, c.occurred_at.label("at"), c.state)
            .where(c.machine.in_(list(machines)))
            .order_by(c.machine, func.coalesce(c.task_uuid, c.run), c.occurred_at, c.id)
        ).all()
        lanes = db.execute(
            select(_lanes.c.task_uuid, _lanes.c.observed_at.label("at"), _lanes.c.new_status.label("state")).order_by(
                _lanes.c.task_uuid, _lanes.c.observed_at, _lanes.c.id
            )
        ).all()
    written: list[dict[str, Any]] = []
    paths = [((row.machine, _key(row)), row.machine, row) for row in moves]
    paths += [((_LANE, row.task_uuid), _LANE, row) for row in lanes]
    for _, group in groupby(paths, key=lambda item: item[0]):
        points = [(machine, row) for _, machine, row in group]
        for n, (machine, row) in enumerate(points):
            before = points[n - 1][1] if n else None
            if row.at < counted_from:
                move = machine, day_of(row.at), (before.state or "") if before else "", row.state or ""
                counts[move] += 1
                seconds[move] += max(row.at - before.at, 0.0) if before else 0.0
            after = points[n + 1][1] if n + 1 < len(points) else None
            uuid = row.task_uuid
            if after is None or uuid is None or row.state is None:
                continue
            if (uuid, machine, row.at) in held:
                continue
            held.add((uuid, machine, row.at))
            spend = None if row.at < spend_from else _spend(steps.get(uuid, ([], [])), row.at, after.at)
            written.append(
                {
                    "task_uuid": uuid, "machine": machine, "state": row.state, "entered_at": row.at,
                    "seconds": after.at - row.at, "reconstructed": True, "spend": spend,
                }
            )  # fmt: skip
    with engine.begin() as db:
        for start in range(0, len(written), _BATCH):
            db.execute(sqlite.insert(stays).on_conflict_do_nothing(), written[start : start + _BATCH])
        counted = _count(db, counts, seconds, counted_from)
    return len(written), counted


def _spent(engine: Engine, names: _Names) -> dict[str, tuple[list[float], list[dict[str, Any]]]]:
    """Each task's Model steps the spend folds hold, by UUID: their times and the steps, oldest first."""
    by_task: dict[str, list[dict[str, Any]]] = defaultdict(list)
    with engine.connect() as db:
        for result in db.execute(select(signal_folds.c.result).where(signal_folds.c.view == "spend")).scalars():
            for step in result["steps"]:
                if uuid := names(step["task"]):
                    by_task[uuid].append(step)
    return {uuid: ([s["at"] for s in ordered], ordered) for uuid, held in by_task.items() for ordered in [sorted(held, key=lambda s: s["at"])]}


def _spend(steps: tuple[list[float], list[dict[str, Any]]], since: float, until: float) -> list[dict[str, Any]]:
    times, held = steps
    pairs: list[dict[str, Any]] = []
    for step in held[bisect_left(times, since) : bisect_left(times, until)]:
        pairs = stay_spend.added(pairs, step)
    return pairs


def _count(db: Connection, counts: Counter, seconds: Counter, counted_from: float) -> int:
    marked = sqlite.insert(settings).values(key=_COUNTED, value={"counted_from": counted_from}, updated_at=time.time())
    if not counts or not db.execute(marked.on_conflict_do_nothing()).rowcount:
        return 0
    c = daily_report.c
    rows = [
        {"machine": machine, "day": day, "from_state": before, "to_state": after, "count": n, "seconds": seconds[machine, day, before, after]}
        for (machine, day, before, after), n in counts.items()
    ]
    for start in range(0, len(rows), _BATCH):
        added = sqlite.insert(daily_report)
        db.execute(
            added.on_conflict_do_update(
                index_elements=[c.machine, c.day, c.from_state, c.to_state],
                set_={"count": c.count + added.excluded.count, "seconds": c.seconds + added.excluded.seconds},
            ),
            rows[start : start + _BATCH],
        )
    return len(rows)


def _traces(engine: Engine, names: _Names) -> int:
    """Write each session's cases, from its steps fold, as Traces: the last one unfinished, as the session left it."""
    written: list[dict[str, Any]] = []
    with engine.connect() as db:
        folds = db.execute(select(signal_folds.c.harness, signal_folds.c.session, signal_folds.c.result).where(signal_folds.c.view == "steps")).all()
        before = db.execute(select(func.count()).select_from(traces)).scalar_one()
    for harness, session, result in folds:
        cases = cases_of([{"step": step} for step in result])
        for n, case in enumerate(cases):
            if case["activities"]:
                written.append(
                    {
                        "harness": harness, "session": session, "task_uuid": names(case["task"]) or case["task"],
                        "skill": case["skill"], "started_at": case["started_at"], "ended_at": case["ended_at"],
                        "activities": case["activities"], "cluster_key": cluster_key(case["activities"]), "unfinished": n == len(cases) - 1,
                    }
                )  # fmt: skip
    with engine.begin() as db:
        for start in range(0, len(written), _BATCH):
            db.execute(sqlite.insert(traces).on_conflict_do_nothing(), written[start : start + _BATCH])
        return db.execute(select(func.count()).select_from(traces)).scalar_one() - before


def _named(title: str | None, head_ref: str | None, keys: TaskKeys) -> set[str]:
    whole = re.compile(keys.key.pattern, keys.key.flags | re.I)
    titled = {word.lower() for word in _WORD.findall(title or "") if whole.fullmatch(word)}
    branch = keys.for_branch(head_ref or None)
    return titled | ({branch.lower()} if branch else set())


def _links(engine: Engine, keys: TaskKeys, names: _Names) -> int:
    """Link each pull request the PR store holds to each task its title or branch names that holds no link to it."""
    links = TaskLinks(engine)
    with engine.connect() as db:
        held = {tuple(row) for row in db.execute(select(task_links.c.task, task_links.c.ref))}
        pulls = db.execute(select(pull_requests.c.repo, pull_requests.c.number, pull_requests.c.title, pull_requests.c.head_ref)).all()
    written = 0
    for repo, number, title, head_ref in pulls:
        ref = f"change:github:{repo}:{number}"
        branch = names(keys.for_branch(head_ref))
        named = {uuid for name in _named(title, head_ref, keys) if (uuid := names(name))}
        for uuid in sorted(named, key=lambda uuid: uuid != branch):
            if (uuid, ref) in held:
                continue
            try:
                links.put(uuid, "delivers" if uuid == branch else "cites", ref, REQUESTED_BY)
            except DeliveredElsewhere:
                links.put(uuid, "cites", ref, REQUESTED_BY)
            held.add((uuid, ref))
            written += 1
    return written


def main(argv: Sequence[str] | None = None) -> int:
    """Convert the configured store's history; 0 when the run finished."""
    parser = argparse.ArgumentParser(
        prog="starpulse convert-history", description="give every task's earlier history its path, Stays, Traces and PR links, once"
    )
    parser.add_argument("--config", type=Path, help="the TOML config the server runs with (default starpulse.toml)")
    parser.add_argument(
        "--spend-from", type=float, required=True, help="epoch seconds the session folds start: an earlier Stay's spend is unknown"
    )
    parser.add_argument(
        "--counted-from", type=float, required=True, help="epoch seconds of the first move the live daily report counted"
    )
    args = parser.parse_args(argv)
    path = discover(args.config)
    try:
        config = load(path)
    except (ConfigError, OSError, ValueError) as exc:
        parser.error(f"{path}: {exc}")
    base = path.parent if path else Path.cwd()
    try:
        board, machines, *_ = declared(config, base)
    except (OSError, ValueError) as exc:
        parser.error(f"the board does not assemble: {exc}")
    store = history_store(config, base, machines)
    board_machines = {name: m for name, m in machines.items() if name not in {*SESSION_MACHINES, *CI_MACHINES}}
    archive = base / config.event_log_archive_dir
    report = convert(store, board_machines, archive, board.keys or native_keys(), spend_from=args.spend_from, counted_from=args.counted_from)
    print(json.dumps({"store": store.engine.url.render_as_string(hide_password=True)} | report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
