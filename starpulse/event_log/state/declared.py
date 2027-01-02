"""The rows of what settings and the program declare, the accounts, harnesses and adapters, which give each its `id`."""

import time
from collections.abc import Iterable

from sqlalchemy import select
from sqlalchemy.engine import Engine

from starpulse.event_log.schema.tables import accounts, harnesses
from starpulse.event_log.writer import client
from starpulse.event_log.writer.writes import KeepDeclared


def keep(
    engine: Engine, account_keys: Iterable[tuple[str, str]], harness_names: Iterable[str], adapter_names: Iterable[str]
) -> None:
    """Keep a row for each account, as `(harness, name)`, harness and adapter named that has none; a stored row, its id
    included, is left as it is. An adapter's new row is off with no settings, as one with no row reads."""
    client.write(
        engine,
        KeepDeclared(
            accounts=list(account_keys),
            harnesses=list(harness_names),
            adapters=list(adapter_names),
            updated_on=time.time(),
        ),
    )


def account_ids(engine: Engine) -> dict[tuple[str, str], str]:
    """The id of each account kept, by its harness and name."""
    with engine.connect() as db:
        rows = db.execute(select(accounts.c.harness, accounts.c.name, accounts.c.id)).all()
    return {(row.harness, row.name): row.id for row in rows}


def harness_ids(engine: Engine) -> dict[str, str]:
    """The id of each harness kept, by its name."""
    with engine.connect() as db:
        return dict(db.execute(select(harnesses.c.name, harnesses.c.id)).tuples().all())
