"""The counts and durations of the moves of the machines that keep no history, as Prometheus counters."""

from collections import defaultdict

from sqlalchemy import Engine, select

from starpulse.event_log.tables import worker_state
from starpulse.flow_metrics.adapters.outbound.machine_moves import PREFIX


def latest_only_exposition(engine: Engine) -> str:
    """`starpulse_machine_moves_total` and `starpulse_machine_move_seconds_total` per machine, state left and state
    entered, summed over the counts each process keeps (`from_state` is empty for a machine's first move)."""
    c = worker_state.c
    with engine.connect() as db:
        kept = db.execute(select(c.state).where(c.name.startswith(PREFIX, autoescape=True))).scalars().all()
    totals: defaultdict[tuple[str, str, str], list[float]] = defaultdict(lambda: [0, 0.0])
    for rows in kept:
        for machine, before, after, n, seconds in rows:
            cell = totals[machine, before, after]
            cell[0] += n
            cell[1] += seconds
    lines = []
    for name, help_text, index in (
        ("starpulse_machine_moves_total", "Moves recorded on the machines that keep only their latest event.", 0),
        ("starpulse_machine_move_seconds_total", "Seconds those machines spent in the state each move left.", 1),
    ):
        lines += [f"# HELP {name} {help_text}", f"# TYPE {name} counter"]
        lines += [
            f'{name}{{machine="{m}",from_state="{b}",to_state="{a}"}} {cell[index] if index else int(cell[0])}'
            for (m, b, a), cell in sorted(totals.items())
        ]
    return "\n".join([*lines, ""])
