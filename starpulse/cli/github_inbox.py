"""`starpulse github requeue|dismiss|restore <delivery_id>`, `purge`, `retire`: settle a delivery a consumer left dead
(`events` unless `--consumer` names another).

`requeue` makes it pending again with its attempts spent anew; `dismiss` skips it for good and keeps its last error. Either
clears it from `starpulse_github_dead_rows`. A delivery that is not dead is left as it is and the command exits 1.

`starpulse github purge` takes no delivery and no consumer: it empties the bodies every consumer skipped, deletes the
deliveries past their retention that none has pending and archives the ones a dead row names, which a daily command job runs.
`replay <owner/name#N>` makes the `pulls` consumer (`--consumer` names another) read again the newest 20 deliveries of that pull request, whatever their status, so a
record that missed one is written from it; the record's own newer fields win (an older delivery writes nothing), and the
command prints who asked to stderr.
`restore <delivery_id>` puts an archived delivery back so `requeue` can retry it.
`blame <delivery_id>` reads GitHub's log of attempts at a delivery against the inbox's row for it and prints one line, `us:`
or `them:` and the numbers: a late first attempt or none is GitHub's, one the listener refused, answered with no row or
saved late is ours. It reads the log back to the delivery's stamp, a page per 100 attempts, so name one recent delivery.
`starpulse github retire --before <epoch seconds>` skips the consumer's pending deliveries never tried and saved before
then, but a `pulls` merge: a backlog it would only claim to re-read pull requests.
"""

import argparse
import getpass
import os
import re
import sys
import time
from pathlib import Path

lazy from starpulse.event_log.opening import open_event_log
lazy from starpulse.github.adapters.inbound.redeliver import attempts_at
lazy from starpulse.github.adapters.outbound.app_jwt import app_jwt
lazy from starpulse.github.adapters.outbound.inbox import SqlInbox
lazy from starpulse.github.adapters.outbound.purge import purge, restore
lazy from starpulse.github.adapters.outbound.queue import SqlQueue
lazy from starpulse.github.adapters.outbound.rest import GitHubError, connect_client
lazy from starpulse.github.model.blame import blame, stamped
lazy from starpulse.pulls.adapters.inbound.pull_deliveries import CONSUMER, URGENT
lazy from starpulse.runtime.config import discover, load

__all__ = ["main"]


def _blame(token_env: str | None, inbox: SqlInbox, guid: str) -> int:
    if not token_env:
        print("github: no reconcile_token_env, so GitHub's log cannot be read", file=sys.stderr)
        return 1
    try:
        made_at = stamped(guid)
        client = connect_client(lambda: os.environ.get(token_env), app_jwt, caller="blame")
        print(blame(attempts_at(client, guid, made_at), inbox.received_at(guid), made_at))
    except (GitHubError, ValueError) as exc:
        print(f"github: {guid}: {exc}", file=sys.stderr)
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="starpulse github", description=__doc__)
    parser.add_argument("action", choices=["requeue", "dismiss", "restore", "purge", "retire", "replay", "blame"])
    parser.add_argument("delivery_id", nargs="?", help="the X-GitHub-Delivery id of the dead delivery")
    parser.add_argument("--config", type=Path, help="the starpulse.toml with the [github] table, as `serve` reads it")
    parser.add_argument(
        "--consumer",
        help="the inbox consumer whose dead delivery to settle (`events`), or whose deliveries to replay (`pulls`)",
    )
    parser.add_argument(
        "--before", type=float, help="retire: the epoch seconds the retired deliveries were saved before"
    )
    args = parser.parse_args(argv)
    args.consumer = args.consumer or ("pulls" if args.action == "replay" else "events")
    pull = re.fullmatch(r"([\w.-]+/[\w.-]+)#(\d+)", args.delivery_id or "") if args.action == "replay" else None
    if args.action == "replay" and not pull:
        parser.error("replay needs a pull request as owner/name#N")
    whole = args.action in ("purge", "retire")
    if whole == bool(args.delivery_id):
        parser.error("purge and retire take no delivery_id; requeue, dismiss, restore and blame need one")
    if (args.action == "retire") != (args.before is not None):
        parser.error("--before goes with retire alone, which needs it")

    try:
        path = discover(args.config)
        config = load(path)
        if config.github is None:
            raise ValueError("no [github] table in the config")
        log = open_event_log(config.database_url, path)
        urgent = URGENT if args.consumer == CONSUMER else ()  # a retire keeps the merges the backlog holds
        queue = SqlQueue(log.engine, args.consumer, urgent=urgent)
        archive = path.parent / config.event_log_archive_dir / "github-inbox"
    except (OSError, ValueError) as exc:
        print(f"github: config unreadable: {exc}", file=sys.stderr)
        return 1
    try:
        if args.action == "purge":
            purge(log.engine, archive, time.time)
            print("purge: done")
            return 0
        if args.action == "restore":
            if not restore(log.engine, archive, args.delivery_id):
                print(f"github: {args.delivery_id} is in no archive file", file=sys.stderr)
                return 1
            print(f"restore: {args.delivery_id}")
            return 0
        if args.action == "retire":
            print(f"retire: {queue.retire(args.before)} deliveries of {args.consumer}")
            return 0
        if args.action == "blame":
            return _blame(config.github.reconcile_token_env, SqlInbox(log.engine), args.delivery_id)
        if pull:
            replayed = queue.replay(pull[1], int(pull[2]))
            print(f"replay: {getpass.getuser()} asked for {args.delivery_id} on {args.consumer}", file=sys.stderr)
            print(f"replay: {len(replayed)} deliveries of {args.delivery_id} to {args.consumer}")
            return 0
        settled = getattr(queue, args.action)(args.delivery_id)
    finally:
        log.close()
    if not settled:
        print(
            f"github: {args.delivery_id} is not a dead delivery with its body in the inbox (`restore` an archived one first)",
            file=sys.stderr,
        )
        return 1
    print(f"{args.action}: {args.delivery_id}")
    return 0
