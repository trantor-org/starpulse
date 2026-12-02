"""`starpulse convert-history`: writes the PR links an old task lacks, once.

    starpulse convert-history --config starpulse.toml [--dry-run]

Each pull request the PR store holds becomes the link of each task its title or branch names: the branch's task `delivers`
it, the others `cite` it. Nothing else of the earlier history is converted: no state, Stay or Trace is reconstructed. Every
write is idempotent, so a second run changes nothing, and `--dry-run` counts what a run would write without writing. The run
prints one JSON line with the pull requests it read and the links it wrote (or, dry, would write). Stop `serve` first for a
run on the live store.
"""

import argparse
import json
import re
import sys
from collections.abc import Sequence
from pathlib import Path

from sqlalchemy import Engine, select

from starpulse.board.adapters.native_scan import native_keys
from starpulse.board.adapters.task_links import DeliveredElsewhere, TaskLinks
from starpulse.contracts.task_keys import TaskKeys
from starpulse.event_log.readmodel.read_model import ReadModel
from starpulse.event_log.tables import pull_requests, retired_tasks, task_links
from starpulse.runtime.assembly import declared, history_store
from starpulse.runtime.config import ConfigError, discover, load

__all__ = ["convert", "main"]

REQUESTED_BY = "conversion:history"
_WORD = re.compile(r"[\w-]+(?:\.[\w-]+)*")


def _uuid(read: ReadModel, keys: TaskKeys, retired: dict[str, str], name: str | None) -> str | None:
    """A task name's UUID: the board's task by id, by its key's spelling or an alias, else the retired task's."""
    if not name:
        return None
    spelled = keys.canonical(name)
    row = read.task(name) or read.task(spelled)
    return row["uuid"] if row else retired.get(name.lower()) or retired.get(spelled.lower())


def _named(title: str | None, head_ref: str | None, keys: TaskKeys) -> set[str]:
    whole = re.compile(keys.key.pattern, keys.key.flags | re.I)
    titled = {word.lower() for word in _WORD.findall(title or "") if whole.fullmatch(word)}
    branch = keys.for_branch(head_ref or None)
    return titled | ({branch.lower()} if branch else set())


def convert(engine: Engine, keys: TaskKeys, *, dry_run: bool = False) -> dict[str, int]:
    """Link each pull request the PR store holds to each task its title or branch names that holds no link to it; the
    counts of the pull requests read and the links written, or with `dry_run` the links a run would write."""
    read, links = ReadModel(engine), TaskLinks(engine)
    with engine.connect() as db:
        retired = {task.lower(): uuid for uuid, task in db.execute(select(retired_tasks.c.uuid, retired_tasks.c.task))}
        held = {tuple(row) for row in db.execute(select(task_links.c.task, task_links.c.ref))}
        pulls = db.execute(select(pull_requests.c.repo, pull_requests.c.number, pull_requests.c.title, pull_requests.c.head_ref)).all()
    missing = 0
    with read.pinned():
        for repo, number, title, head_ref in pulls:
            ref = f"change:github:{repo}:{number}"
            branch = _uuid(read, keys, retired, keys.for_branch(head_ref))
            named = {uuid for name in _named(title, head_ref, keys) if (uuid := _uuid(read, keys, retired, name))}
            for uuid in sorted(named, key=lambda uuid: uuid != branch):
                if (uuid, ref) in held:
                    continue
                held.add((uuid, ref))
                missing += 1
                if dry_run:
                    continue
                try:
                    links.put(uuid, "delivers" if uuid == branch else "cites", ref, REQUESTED_BY)
                except DeliveredElsewhere:
                    links.put(uuid, "cites", ref, REQUESTED_BY)
    return {"pull_requests": len(pulls), "would_write" if dry_run else "links": missing}


def main(argv: Sequence[str] | None = None) -> int:
    """Link the configured store's old pull requests to their tasks; 0 when the run finished."""
    parser = argparse.ArgumentParser(prog="starpulse convert-history", description="write the PR links an old task lacks, once")
    parser.add_argument("--config", type=Path, help="the TOML config the server runs with (default starpulse.toml)")
    parser.add_argument("--dry-run", action="store_true", help="count the links a run would write, and write none")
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
    report = convert(store.engine, board.keys or native_keys(), dry_run=args.dry_run)
    print(json.dumps({"store": store.engine.url.render_as_string(hide_password=True)} | report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
