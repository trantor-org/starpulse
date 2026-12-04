"""Keep what each session was counted for, so the skill-cost worker needs no counted step rows.

The worker used to keep a copy of a session's step rows and now keeps their totals. Without the totals of what it already
counted, the next export of a session would count all its calls and its first prompt again.

Revision ID: 0115
Revises: 0114
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0115"
down_revision: str | tuple[str, ...] | None = "0114"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_MAIN = "json_each(f.result) AS s WHERE json_extract(s.value, '$.origin') = 'main'"
_SEED = f"""
INSERT OR IGNORE INTO starpulse_signal_folds
    (view, harness, session, first_at, last_at, folded_through, basis, result)
SELECT 'counted_calls', f.harness, f.session, f.first_at, f.last_at, f.folded_through, f.basis, json_object(
    'calls', json((
        SELECT json_group_object(name, n) FROM (
            SELECT a.value AS name, count(*) AS n
            FROM json_each(f.result) AS s, json_each(s.value, '$.activities') AS a
            WHERE json_extract(s.value, '$.origin') = 'main'
            GROUP BY a.value
        )
    )),
    'prompt', (
        SELECT prompt FROM (
            SELECT s.key AS place, json_extract(s.value, '$.tokens.input')
                + json_extract(s.value, '$.tokens.cache_read')
                + json_extract(s.value, '$.tokens.cache_write') AS prompt
            FROM {_MAIN}
        ) WHERE prompt > 0 ORDER BY place LIMIT 1
    )
)
FROM starpulse_signal_folds AS f WHERE f.view = 'counted_steps'
"""


def upgrade() -> None:
    op.execute(_SEED)


def downgrade() -> None:
    op.execute("DELETE FROM starpulse_signal_folds WHERE view = 'counted_calls'")
