"""Price stored spend again at each model's published cache prices, from the token counts, which stay as they are.

A stored row does not say which of its cache writes the main session made, kept one hour, and which a subagent made,
kept five minutes, so their share is inferred from the model and effort the task's sessions ran: an opening step's
writes are the main session's; a row of no session's pair holds a subagent's; a row of a session's pair is shared, as
a subagent may run the same pair, and counts 70% one-hour; a task with no recorded pair counts 50%. The shares are those
that matched the transcripts of one Claude Code board.

A settled task keeps the norm it settled against, priced again by how much the spend of its cell's tasks of its main
profile moved, or of all its cell's when under five have that profile. Every stored phase weight is marked stale, so the
`signal-folds` worker weighs each finished task, its cell's norm and its record again at its start. The downgrade prices
the same rows at the earlier weights.

Revision ID: c4f7a1d9e2b6
Revises: b8e3f1a6c2d9
"""

from collections.abc import Sequence

from alembic import op

revision: str = "c4f7a1d9e2b6"
down_revision: str | tuple[str, ...] | None = "b8e3f1a6c2d9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: A cache read's price against an uncached input token, by the row's model, as of this revision.
_PUBLISHED_READ = (
    "CASE WHEN s.model GLOB '*fable-5-[12]' OR s.model GLOB '*fable-5-[12][^0-9]*' "
    "OR s.model GLOB '*mythos-5-[12]' OR s.model GLOB '*mythos-5-[12][^0-9]*' THEN 0.025 "
    "WHEN s.model GLOB '*opus-5-[56]' OR s.model GLOB '*opus-5-[56][^0-9]*' "
    "OR s.model GLOB '*sonnet-5-[56]' OR s.model GLOB '*sonnet-5-[56][^0-9]*' THEN 0.05 ELSE 0.1 END"
)
#: A cache write's, 2 for one hour and 1.25 for five minutes, at the row's inferred share of one-hour writes.
_PUBLISHED_WRITE = (
    "1.25 + 0.75 * CASE WHEN known.task_id IS NULL THEN 0.5 WHEN main.task_id IS NULL THEN 0.0 ELSE 0.7 END"
)


def upgrade() -> None:
    _price(_PUBLISHED_READ, _PUBLISHED_WRITE, opening="2.0")


def downgrade() -> None:
    _price("0.1", "1.25", opening="1.25")


def _price(read: str, write: str, *, opening: str) -> None:
    """Weigh each `task_spend` row at `read` and `write`, its opening step's writes at `opening`, and move the settled
    figures by as much."""
    op.execute(
        "CREATE TEMP TABLE repriced AS "
        "WITH main AS (SELECT DISTINCT task_id, model, coalesce(effort, '') AS effort FROM session_tasks "
        "WHERE model IS NOT NULL), known AS (SELECT DISTINCT task_id FROM main), "
        f"held AS (SELECT s.*, e.task_id AS task, e.occurred_on AS at, {read} AS read, {write} AS write "
        "FROM task_spend AS s JOIN machine_events AS e ON e.id = s.machine_event_id "
        "LEFT JOIN known ON known.task_id = e.task_id "
        "LEFT JOIN main ON main.task_id = e.task_id AND main.model = s.model AND main.effort = s.effort) "
        # `old`: the earlier weights from the tokens, so a task's main profile is one both upgrading and downgrading
        "SELECT id, task, at, model, effort, wte AS was, "
        "input + 5 * output + 0.1 * cache_read + 1.25 * cache_write AS old, "
        f"input + 5 * output + read * cache_read + {opening} * opening_cache_write "
        "+ write * (cache_write - opening_cache_write) AS wte, "
        "opening_input + 5 * opening_output + read * opening_cache_read "
        f"+ {opening} * opening_cache_write AS opening_wte, "
        "building_input + 5 * building_output + read * building_cache_read "
        "+ write * building_cache_write AS building_wte FROM held"
    )
    op.execute("CREATE INDEX temp.ix_repriced_task ON repriced (task, at)")
    op.execute("CREATE INDEX temp.ix_repriced_id ON repriced (id)")
    op.execute(
        # `found.moved`: how much the task's spend before the settle moved. `found.norm`: how much its norm did, the
        # median of how much each task of its main profile in its cell did, under five of them each task of the cell, as
        # a norm is a median of them. SQLite takes `own`'s other columns from the row holding its `max`
        "WITH pair AS (SELECT task, model, effort, total(old) AS old FROM repriced GROUP BY task, model, effort), "
        "own AS (SELECT task, model || '-' || effort AS profile, max(old) FROM pair GROUP BY task), "
        "each AS MATERIALIZED (SELECT r.task, task.kind, task.size, own.profile, total(r.wte) / total(r.was) AS moved "
        "FROM repriced AS r JOIN tasks AS task ON task.id = r.task JOIN own ON own.task = r.task "
        "GROUP BY r.task HAVING total(r.was) > 0), "
        # a null profile is the whole cell
        "grouped AS (SELECT kind, size, profile, moved FROM each UNION ALL SELECT kind, size, NULL, moved FROM each), "
        "ranked AS (SELECT *, row_number() OVER (PARTITION BY kind, size, profile ORDER BY moved) AS nth, "
        "count(*) OVER (PARTITION BY kind, size, profile) AS held FROM grouped), "
        "cell AS MATERIALIZED (SELECT kind, size, profile, avg(moved) AS moved FROM ranked "
        "WHERE nth IN ((held + 1) / 2, (held + 2) / 2) AND (profile IS NULL OR held >= 5) "
        "GROUP BY kind, size, profile), "
        "found AS MATERIALIZED (SELECT settled.id, total(r.wte) / total(r.was) AS moved, "
        "coalesce(same.moved, cell.moved) AS norm "
        "FROM settled_spend AS settled JOIN repriced AS r ON r.task = settled.task_id AND r.at < settled.settled_on "
        "JOIN each AS task ON task.task = settled.task_id "
        "JOIN cell ON cell.kind IS task.kind AND cell.size IS task.size AND cell.profile IS NULL "
        "LEFT JOIN cell AS same ON same.kind IS task.kind AND same.size IS task.size AND same.profile = task.profile "
        "GROUP BY settled.id HAVING total(r.was) > 0) "
        "UPDATE settled_spend SET wte = settled_spend.wte * found.moved, "
        "ratio = ratio * found.moved / found.norm, wps_ratio = wps_ratio * found.moved / found.norm "
        "FROM found WHERE settled_spend.id = found.id"
    )
    op.execute(
        "UPDATE task_spend SET wte = r.wte, opening_wte = r.opening_wte, building_wte = r.building_wte "
        "FROM repriced AS r WHERE task_spend.id = r.id"
    )
    op.execute("DROP TABLE temp.repriced")
    # a weight whose finish is not its task's is weighed again at the worker's start (`queries.unweighed`)
    op.execute("UPDATE spend_weights SET finished_on = strftime('%Y-%m-%d %H:%M:%f', finished_on, '+1 seconds')")
