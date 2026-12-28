"""Lets a chain run again over what a downgrade left in place.

A revision that only adds keeps its column or table on downgrade, as the older release ignores it, so the next upgrade
reaches an `add_column` or `create_table` the store already holds. Importing this makes both skip it, on this chain alone.
"""

from typing import Any

from alembic.operations import Operations, ops, toimpl
from sqlalchemy import inspect

from starpulse.event_log.schema.tables import VERSION_TABLE


def _held(operations: Operations, table: str, column: str | None = None) -> bool:
    context = operations.migration_context
    if context.version_table != VERSION_TABLE:
        return False
    store = inspect(operations.get_bind())
    if column is None:
        return store.has_table(table)
    return any(held["name"] == column for held in store.get_columns(table))


def _add_column(operations: Operations, operation: ops.AddColumnOp) -> None:
    if not _held(operations, operation.table_name, operation.column.name):
        toimpl.add_column(operations, operation)


def _create_table(operations: Operations, operation: ops.CreateTableOp) -> Any:
    if _held(operations, operation.table_name):
        return operation.to_table(operations.migration_context)
    return toimpl.create_table(operations, operation)


Operations.implementation_for(ops.AddColumnOp, replace=True)(_add_column)
Operations.implementation_for(ops.CreateTableOp, replace=True)(_create_table)
