"""`starpulse serve|<verb> ...` (or `python -m starpulse`): the package's command line.

`serve` runs the view (`starpulse.runtime.serving.server`), `api` serves the API alone (`starpulse.runtime.workers.worker`),
`init` scaffolds a first install (`starpulse.cli.setup.init`), `event emit` publishes one CloudEvent to the JetStream
ingest (`starpulse.cli.report.event`), `prune` runs one pass of the retention prune (`starpulse.runtime.store.prune`), `migrate`
brings the store to its schema (`starpulse.runtime.store.migrate`), `revisions` prints the migration chain the release
ships as JSON
(`starpulse.runtime.store.revisions`), `import-history` adds a
board's earlier lane changes to the store (`starpulse.runtime.store.history_import`), `openapi` prints the API description
(`starpulse.views.adapters.inbound.fastapi_document`), `tables` prints the table description
(`starpulse.event_log.schema.schema_document`), `restart-needed` says whether a config change needs `serve` restarted
(`starpulse.runtime.supervising.closure`), `wait-ready` waits for a restarted server (`starpulse.runtime.serving.events`); each
reads the rest of the line with its own flags, so `starpulse serve --help` lists the server's. Any other word is a process verb (`config check`, `doctor`, `skills`, `help`) that
prints JSON (`starpulse.cli.ops.verbs`); `starpulse help --agent` lists them, and the board is reached through the MCP tools.
"""

import importlib
import sys
from collections.abc import Callable

lazy from starpulse.cli.ops import verbs
lazy from starpulse.runtime.config.file import SettingsMovedError
lazy from starpulse.runtime.supervising import hold


def _lazy(module: str, entry: str = "main") -> Callable[[list[str]], int | None]:
    """A subcommand's `main` (or `entry`), imported when it runs: an agent verb never pays for the server's or the event
    log's imports."""

    def run(argv: list[str]) -> int | None:
        return getattr(importlib.import_module(module), entry)(argv)

    return run


COMMANDS: dict[str, Callable[[list[str]], int | None]] = {
    "serve": _lazy("starpulse.runtime.serving.server"),
    "init": _lazy("starpulse.runtime.sessions.account_route", "init"),
    "event": _lazy("starpulse.cli.report.event"),
    "api": _lazy("starpulse.runtime.workers.worker", "api"),
    "worker": _lazy("starpulse.runtime.workers.worker"),
    "migrate": _lazy("starpulse.runtime.store.migrate"),
    "prune": _lazy("starpulse.runtime.store.prune"),
    "revisions": _lazy("starpulse.runtime.store.revisions"),
    "import-history": _lazy("starpulse.runtime.store.history_import"),
    "doc-index": _lazy("starpulse.runtime.store.doc_index"),
    "refold-runs": _lazy("starpulse.runtime.store.refold_runs"),
    "machines": _lazy("starpulse.runtime.store.machine_files"),
    "reload": _lazy("starpulse.runtime.supervising.control"),
    "backup": _lazy("starpulse.runtime.store.backup"),
    "compact": _lazy("starpulse.runtime.store.compact"),
    "openapi": _lazy("starpulse.views.adapters.inbound.fastapi_document"),
    "tables": _lazy("starpulse.event_log.schema.schema_document"),
    "restart-needed": _lazy("starpulse.runtime.supervising.closure"),
    "wait-ready": _lazy("starpulse.runtime.serving.events"),
}


def main(argv: list[str] | None = None) -> int | None:
    argv = sys.argv[1:] if argv is None else argv
    try:
        if argv and argv[0] in COMMANDS:
            if argv[0] in ("api", "worker"):
                hold.watch_supervisor()
            return COMMANDS[argv[0]](argv[1:])

        return verbs.main(argv)
    except SettingsMovedError as exc:
        print(f"starpulse: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
