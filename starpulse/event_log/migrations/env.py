"""Alembic's environment for the history schema: online only, on the connection `eventlog.migrate` or the hub passes in,
else, from the command line, on the store `-x url=<SQLAlchemy URL>` names."""

from contextlib import nullcontext

from alembic import context, op
from alembic.script import Script
from sqlalchemy import create_engine
from starpulse.event_log.migrations.compared import METADATA, include_object
from starpulse.event_log.tables import VERSION_TABLE

#: The revision that reads the task history through the running release's table declarations.
_STAMPS = "0074"


def _lend_current_name(script: Script) -> None:
    """At 0074 the table still has its prefixed name, and a revision on main is never edited: rename it around the run."""
    revision = vars(script.module)
    upgrade = revision["upgrade"]

    def renamed() -> None:
        op.rename_table("starpulse_stream_events", "stream_events")
        upgrade()
        op.rename_table("stream_events", "starpulse_stream_events")

    revision["upgrade"] = renamed


passed = context.config.attributes.get("connection")
if passed is not None:
    opened = nullcontext(passed)
elif url := context.get_x_argument(as_dictionary=True).get("url"):
    opened = create_engine(url).connect()
else:
    raise SystemExit("name the store: alembic -c <this chain's alembic.ini> -x url=sqlite:///<scratch file> ...")
with opened as connection:
    context.configure(
        connection=connection,
        target_metadata=METADATA,
        version_table=VERSION_TABLE,
        include_object=include_object,
        render_as_batch=True,
    )
    for script in context.script.walk_revisions():
        if script.revision == _STAMPS:
            _lend_current_name(script)
    with context.begin_transaction():
        context.run_migrations()
