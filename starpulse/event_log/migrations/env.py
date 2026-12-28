"""Alembic's environment for the history schema: online only, on the connection `eventlog.migrate` or the hub passes in,
else, from the command line, on the store `-x url=<SQLAlchemy URL>` names."""

from contextlib import nullcontext

from alembic import context
from sqlalchemy import create_engine

from starpulse.event_log.migrations import kept  # noqa: F401 -- registers the operations that skip what a store holds
from starpulse.event_log.migrations.compared import METADATA, include_object
from starpulse.event_log.schema.tables import VERSION_TABLE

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
    with context.begin_transaction():
        context.run_migrations()
