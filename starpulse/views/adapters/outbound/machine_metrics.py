"""The counts and durations of the moves of the machines that keep no history, as Prometheus counters."""

from sqlalchemy import Engine, func, select

from starpulse.event_log.tables import LATEST_ONLY_MACHINES, daily_report


def latest_only_exposition(engine: Engine) -> str:
    """`starpulse_machine_moves_total` and `starpulse_machine_move_seconds_total` per machine, state left and state
    entered, summed over every day of the daily report (`from_state` is empty for a machine's first move)."""
    c = daily_report.c
    query = (
        select(c.machine, c.from_state, c.to_state, func.sum(c.count), func.sum(c.seconds))
        .where(c.machine.in_(sorted(LATEST_ONLY_MACHINES)))
        .group_by(c.machine, c.from_state, c.to_state)
        .order_by(c.machine, c.from_state, c.to_state)
    )
    with engine.connect() as db:
        rows = db.execute(query).all()
    lines = []
    for name, help_text, index in (
        ("starpulse_machine_moves_total", "Moves recorded on the machines that keep only their latest event.", 3),
        ("starpulse_machine_move_seconds_total", "Seconds those machines spent in the state each move left.", 4),
    ):
        lines += [f"# HELP {name} {help_text}", f"# TYPE {name} counter"]
        lines += [
            f'{name}{{machine="{r[0]}",from_state="{r[1]}",to_state="{r[2]}"}} {float(r[index]) if index == 4 else int(r[index])}'
            for r in rows
        ]
    return "\n".join([*lines, ""])
