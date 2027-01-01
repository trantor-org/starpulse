"""One task's spend reply, assembled by one statement: `spend.phases` and `spend.task_spend` over that task, in SQL.

The norm is looked up from `spend_norms`, and the step medians from the task's `spend_records` row, else
`spend_step_medians`, which `SpendNorm` keeps. `spend.phases` states the rules of each phase; a
change to one is made there and here.

A Stay is at a place `i` in the order its task entered them. Each phase is a signed sum of Stays, each read as it holds its
spend (`raw`), less its opening steps (`known`), or for its building steps alone (`built`). What a rule reads of other
Stays is a lookup in the materialized `stay`, not a layer of window functions, which sorts every Stay again for each.
"""

from sqlalchemy import Engine

from starpulse.contracts.values.state_values import MachineState
from starpulse.event_log.readmodel import task_uuid
from starpulse.event_log.schema.tables import (
    epoch_sql,
    machine_events,
    machine_states,
    machines,
    micros_sql,
    session_tasks,
    spend_norms,
    spend_records,
    spend_step_medians,
    stored,
    task_spend,
)
from starpulse.history.model import spend

__all__ = ["SESSIONS_OF", "real", "reply"]

_UUID = task_uuid.stored_sql("+:task")
_TOKENS = ("steps", *spend.CLASSES)
_SUMMED = (*spend.OPENED, "compactions", "background")
#: Later than every stored time.
_NEVER = "'~'"


def _listed(names: tuple[str, ...]) -> str:
    return ", ".join(f"'{name}'" for name in names)


def real(value: str) -> str:
    """`value` as a JSON number that keeps every bit of it, which `json_object` alone would round."""
    return f"json(CASE WHEN {value} IS NULL THEN 'null' ELSE quote({value}) END)"


def _flag(condition: str) -> str:
    return f"json(iif({condition}, 'true', 'false'))"


_OWN = _listed(spend.OWN_PHASES)
_HELD = ", ".join(
    [f"sum(spent.{part}{name}) AS {part}{name}" for part in ("", "opening_", "building_") for name in spend.OPENED]
    + [f"sum(spent.{name}) AS {name}" for name in ("compactions", "background")]
)

#: `stay`: each Stay a phase reads, `entered` and `span` in seconds (`span` null while open), `next` and `previous` the
#: time and state its machine moved to and from, `own` a Stay of a phase of its own. `held`: the spend of the events
#: inside each, per model and effort: an event is inside the Stay each machine held at its time, the latest one entered at
#: or before it. `+:machine`: see `_CELL`.
_STAYS = f"""
event AS MATERIALIZED (
    SELECT id, seq, machine_id, state_id, occurred_on AS at FROM {machine_events.name} WHERE task_id = {_UUID}),
stay AS MATERIALIZED (
    SELECT row_number() OVER (ORDER BY at, machine, seq) AS i, machine, state, at, {epoch_sql("at")} AS entered,
        ({micros_sql("lead(at) OVER run")} - {micros_sql("at")}) / 1000000.0 AS span, lead(at) OVER run AS next,
        lag(state, 1, 'start') OVER run AS previous, machine IS :machine AND state IN ({_OWN}) AS own
    FROM (
        SELECT named.name AS machine, (SELECT key FROM {machine_states.name} WHERE id = event.state_id) AS state,
            event.at, event.seq
        FROM event JOIN {machines.name} AS named ON named.id = event.machine_id WHERE event.state_id IS NOT NULL)
    WHERE machine IN ('board', 'build', 'qa', 'deliver', +:machine)
    WINDOW run AS (PARTITION BY machine ORDER BY at, seq)),
point AS MATERIALIZED (
    SELECT id, at FROM event
    WHERE EXISTS (SELECT 1 FROM {task_spend.name} AS spent WHERE spent.machine_event_id = event.id)),
run AS (
    SELECT DISTINCT machine FROM stay WHERE machine IN ('board', 'build', :machine)
        OR machine = 'deliver' AND EXISTS (SELECT 1 FROM gated)),
mark AS (
    SELECT machine, at, 0 AS second, i, NULL AS point FROM stay
    UNION ALL
    SELECT run.machine, point.at, 1, NULL, point.id FROM run CROSS JOIN point),
placed AS MATERIALIZED (SELECT max(i) OVER (PARTITION BY machine ORDER BY at, second) AS i, point FROM mark),
held AS MATERIALIZED (
    SELECT placed.i, spent.model, spent.effort, {_HELD}
    FROM placed CROSS JOIN {task_spend.name} AS spent ON spent.machine_event_id = placed.point
    WHERE placed.i IS NOT NULL GROUP BY placed.i, spent.model, spent.effort)"""

#: What the rules of `spend.phases` read of the whole task, one row: `ready_i` and `ready_at` the build's WORKTREE_READY
#: Stay, `d_i` and `d_entered` its first `discovery` one, `straddle` whether a phase's Stay is held past WORKTREE_READY,
#: `ends` when the first Stay `setup` is less (`later`) was entered and `following` the build's next after `discovery`.
_BOUNDS = f"""
readied AS (
    SELECT min(i) AS ready_i, min(at) AS ready_at FROM stay
    WHERE machine = 'build' AND state IN ({_listed(spend.READY)})),
discovered AS (
    SELECT min(i) AS d_i, min(entered) AS d_entered FROM stay WHERE machine = 'build' AND state = '{MachineState.DISCOVERY}'),
straddled AS (
    SELECT *, coalesce((SELECT own FROM stay WHERE machine IS :machine AND at < ready_at ORDER BY i DESC LIMIT 1), 0)
        AS straddle
    FROM readied, discovered),
bounds AS MATERIALIZED (
    SELECT *,
        coalesce((SELECT min(entered) FROM stay WHERE CASE WHEN ready_i IS NULL THEN machine = 'board'
            WHEN straddle THEN machine IS :machine AND at >= ready_at
            ELSE machine = 'build' AND i >= ready_i END), 9e999) AS ends,
        coalesce((SELECT min(entered) FROM stay WHERE machine = 'build' AND i > d_i), 9e999) AS following
    FROM straddled)"""

#: The fixes an `advised` qa round asked for, which are `implement`'s though a `deliver` Stay holds them (`spend._fixes`):
#: the phase machine's deliver Stays before the first gate after that round (`fixing`), and where the gate falls inside
#: one (`gated`), the Stays after it, less what the deliver machine's Stays hold from the gate on.
_FIXES = f"""
fixing AS MATERIALIZED (
    SELECT i, at, next, coalesce((
            SELECT min(gate.at) FROM stay AS gate
            WHERE gate.machine = 'deliver' AND gate.state NOT IN (gate.previous, '{MachineState.START}') AND gate.at >= ended),
        {_NEVER}) AS gate_at
    FROM (
        SELECT i, at, next, (
            SELECT max(advised.at) FROM stay AS advised
            WHERE advised.machine = 'qa' AND advised.state = '{MachineState.ADVISED}' AND advised.at <= own.at) AS ended
        FROM stay AS own WHERE own.own AND own.state = '{MachineState.DELIVER}')
    WHERE ended IS NOT NULL AND at < gate_at),
gated AS MATERIALIZED (SELECT i, gate_at FROM fixing WHERE gate_at < coalesce(next, {_NEVER}))"""

#: `noted`: each Stay with the times each rule counts it. `later` and `early` are what `setup` is less, `reaching` what
#: `discovery` is less where a phase's Stay is held past WORKTREE_READY, `inside` an own Stay opened while a build sat in
#: `discovery`, `taken` and `returned` how often it is taken out of `deliver` and given back.
_NOTED = f"""
ruled AS (
    SELECT stay.*, bounds.*,
        CASE WHEN ready_i IS NULL THEN machine = 'board'
            WHEN straddle THEN machine IS :machine AND at >= ready_at
            ELSE machine = 'build' AND i >= ready_i END AS later,
        coalesce(own AND at < ready_at, 0) AS early,
        machine = 'build' AND state = '{MachineState.DISCOVERY}' AS discovering
    FROM stay, bounds),
noted AS (
    SELECT i, machine, state, own, ready_i, later, early, discovering,
        CASE WHEN NOT straddle OR d_i IS NULL OR ends <= d_entered THEN 0
            WHEN ends >= following THEN i = d_i
            ELSE (machine = 'build' AND i >= d_i) - later END AS reaching,
        own AND EXISTS (
            SELECT 1 FROM stay AS found
            WHERE found.machine = 'build' AND found.state = '{MachineState.DISCOVERY}' AND ruled.entered >= found.entered
                AND ruled.entered < coalesce(found.entered + found.span, 9e999)) AS inside,
        iif(machine IS :machine,
            (i IN (SELECT i FROM fixing)) + (SELECT count(*) FROM gated WHERE gated.i < ruled.i), 0) AS taken,
        iif(machine = 'deliver', (SELECT count(*) FROM gated WHERE gated.gate_at <= ruled.at), 0) AS returned
    FROM ruled)"""

#: How many times each phase but `implement` counts a Stay's spend less its opening steps (`known`).
_KNOWN = {
    "setup": "-setup_on * (later + early)",
    MachineState.DISCOVERY: "discovering - reaching - (own AND inside)",
    MachineState.QA: f"own AND state = '{MachineState.QA}'",
    MachineState.DELIVER: f"(own AND state = '{MachineState.DELIVER}') - taken + returned",
    MachineState.REVIEW_FIX: f"own AND state = '{MachineState.REVIEW_FIX}'",
}
#: Per phase, how many times it counts a Stay's spend as held (`raw`), `known`, and its building steps alone, and whether
#: the Stay's pairs come first in its order (`base`). `implement` is the board's Stays less every other phase.
_WEIGHTS = {
    "setup": ("setup_on AND machine = 'board'", _KNOWN["setup"], "0", "machine = 'board'"),
    MachineState.DISCOVERY: ("0", _KNOWN[MachineState.DISCOVERY], "0", "discovering"),
    "implement": (
        "(machine = 'board') - (setup_on AND machine = 'board')",
        " - ".join(["0", *(f"({known})" for known in _KNOWN.values())]),
        f"own AND state = '{MachineState.QA}'",
        "machine = 'board'",
    ),
    MachineState.QA: (
        "0",
        _KNOWN[MachineState.QA],
        f"-(own AND state = '{MachineState.QA}')",
        f"own AND state = '{MachineState.QA}'",
    ),
    MachineState.DELIVER: ("0", _KNOWN[MachineState.DELIVER], "0", f"own AND state = '{MachineState.DELIVER}'"),
    MachineState.REVIEW_FIX: (
        "0",
        _KNOWN[MachineState.REVIEW_FIX],
        "0",
        f"own AND state = '{MachineState.REVIEW_FIX}'",
    ),
}


def _case(column: int) -> str:
    return "CASE phase " + " ".join(f"WHEN '{name}' THEN {_WEIGHTS[name][column]}" for name in spend.PHASES) + " END"


_SIGNED = ", ".join(
    [
        f"sum(raw * {name} + known * ({name} - opening_{name}) + built * building_{name}) AS {name}"
        for name in spend.OPENED
    ]
    + [f"sum((raw + known) * {name}) AS {name}" for name in ("compactions", "background")]
)
_ORDERS = ", ".join(f"('{name}', {order})" for order, name in enumerate(spend.PHASES))
PHASE_ORDER = f"phase_order(phase, ord) AS (VALUES {_ORDERS})"
#: Each phase's totals: no step or token count below zero, `wte` signed, so the reported phases still net.
_TOTAL = ", ".join(
    [f"max(sum({name}), 0) AS {name}" for name in _TOKENS]
    + ["sum(compactions) AS compactions", "round(total(wte), 6) AS wte"]
)

#: A pair, or a phase's sums, holding a step, or tokens and no step: `spend.phases` counts the same ones.
_PAIR = "(steps > 0 OR (steps = 0 AND max(input, output, cache_read, cache_write) > 0))"
_PHASE = "(sum(steps) > 0 OR (sum(steps) = 0 AND max(sum(input), sum(output), sum(cache_read), sum(cache_write)) > 0))"

#: `spend.whole_turns`.
_WHOLE_TURNS = "(steps = 0 AND wte > 0)"

#: `built`: the profile that spent the most building `wte` in the board machine's Stays (`spend._built_profile`), no
#: row for no building spend.
#: `report`: each phase with a step, a compaction or tokens, with the profile that spent the most `wte` in it.
_REPORT = f"""
{PHASE_ORDER},
opened AS (
    SELECT noted.*, held.*,
        noted.ready_i IS NOT NULL OR max(noted.machine = 'board' AND held.opening_steps <> 0) OVER () AS setup_on
    FROM noted JOIN held ON held.i = noted.i),
built AS (
    SELECT coalesce(nullif(model, ''), 'unknown') || '-' || coalesce(nullif(effort, ''), 'unknown') AS profile
    FROM opened WHERE machine = 'board' GROUP BY model, effort HAVING round(total(building_wte), 6) > 0
    ORDER BY round(total(building_wte), 6) DESC, model, effort LIMIT 1),
signed AS (
    SELECT phase, ord, model, effort, {", ".join(_SUMMED)},
        {", ".join(f"opening_{name}, building_{name}" for name in spend.OPENED)},
        {_case(0)} AS raw, {_case(1)} AS known, {_case(2)} AS built, iif({_case(3)}, opened.i, NULL) AS first_i
    FROM opened CROSS JOIN phase_order),
pair AS (
    SELECT phase, ord, model, effort, {_SIGNED}, min(first_i) AS first_i
    FROM signed WHERE raw OR known OR built OR first_i IS NOT NULL GROUP BY phase, ord, model, effort),
ranked AS (
    SELECT *, sum(iif(steps > 0, steps - background, 0)) OVER (PARTITION BY phase, model) AS unseen,
        row_number() OVER (
            PARTITION BY phase ORDER BY {_PAIR} DESC, round(wte, 6) DESC, first_i IS NULL, first_i, model, effort) AS place
    FROM pair),
report AS (
    SELECT phase, ord, {_TOTAL},
        coalesce(max(iif(place = 1 AND {_PAIR},
            coalesce(nullif(model, ''), 'unknown') || '-' || coalesce(nullif(effort, ''), 'unknown'), NULL)),
            'unknown-unknown') AS profile,
        json_group_array(DISTINCT model ORDER BY model) FILTER (WHERE {_PAIR}) AS models,
        json_group_array(DISTINCT model ORDER BY model) FILTER (WHERE steps > 0 AND unseen <= 0) AS background_models
    FROM ranked GROUP BY phase, ord HAVING sum(compactions) > 0 OR {_PHASE})"""

#: `+:kind`, `+:machine`, `+:cutoff`: SQLite (STAT4) prepares a statement again, at several ms for this one, each time it is bound a
#: value it can weigh against an index's samples, which these are where they stand bare.
_CELL = f"FROM {spend_norms.name} WHERE kind = +:kind AND size = :size AND finished_on >= :since"
_NORM = (
    f"LEFT JOIN {spend_norms.name} AS {{name}} ON {{name}}.kind = +:kind AND {{name}}.size = :size "
    "AND {name}.finished_on >= :since AND {name}.phase = report.phase AND {name}.profile = {profile}"
)
#: Added one by one in phase order, which gives the float `spend.task_spend`'s running total does.
_TASK_WTE = " + ".join(
    ["0.0", *(f"coalesce(max(iif(ord = {order}, wte, NULL)) OVER (), 0)" for order in range(len(spend.PHASES)))]
)

#: Each phase against its cell's stored medians, and the task's total against its norm, as `spend.task_spend` weighs them.
_WEIGHED = f"""
weighed AS (
    SELECT report.*, coalesce(own_norm.median, mixed.median) AS phase_norm,
        CASE WHEN own_norm.median IS NOT NULL THEN report.profile WHEN mixed.median IS NOT NULL THEN 'mixed' END
            AS norm_profile,
        sum(report.wte) OVER (PARTITION BY report.profile) AS profile_wte,
        min(report.ord) OVER (PARTITION BY report.profile) AS profile_ord
    FROM report
    {_NORM.format(name="own_norm", profile="report.profile")}
    {_NORM.format(name="mixed", profile="''")}),
totalled AS (
    SELECT *, {_TASK_WTE} AS task_wte,
        coalesce(
            (SELECT profile FROM built), first_value(profile) OVER (ORDER BY profile_wte DESC, profile_ord)) AS main,
        max(phase IN ({_listed(spend.REVIEWED)}) AND NOT {_WHOLE_TURNS}) OVER () AS reviewed,
        sum(phase_norm) OVER every AS norm_sum, count(phase_norm) OVER every AS normed, count(*) OVER every AS phases
    FROM weighed WINDOW every AS (ORDER BY ord ROWS BETWEEN UNBOUNDED PRECEDING AND UNBOUNDED FOLLOWING)),
judged AS MATERIALIZED (
    SELECT *, CASE WHEN reviewed THEN iif(normed = phases, norm_sum, NULL)
        ELSE (SELECT median {_CELL} AND phase = '{spend.WHOLE}' AND profile IN (main, '') ORDER BY profile = '' LIMIT 1)
        END AS task_norm
    FROM totalled)"""

#: The sessions bound to the task the SQL `{task}` names by UUID.
SESSIONS_OF = f"SELECT count(*) FROM {session_tasks.name} WHERE task_id = {{task}}"
#: Two events from before `:cutoff`, when a call was stored once per machine, that hold spend (`stays.overcounted`).
_OVERCOUNTED = (
    f"(SELECT count(*) FROM {machine_events.name} AS event WHERE event.task_id = {_UUID} AND event.occurred_on < +:cutoff "
    f"AND EXISTS (SELECT 1 FROM {task_spend.name} AS spent WHERE spent.machine_event_id = event.id)) >= 2"
)
_OVER = f"> {spend.FLAG_RATIO} *"

_ROW = f"""json_object(
    'task', :task, 'phase', phase, 'sessions', CASE WHEN phase = 'setup' THEN ({SESSIONS_OF.format(task=_UUID)}) END,
    'kind', :kind, 'size', :size, 'steps', steps, 'input', input, 'output', output,
    'cacheRead', cache_read, 'cacheWrite', cache_write, 'wte', {real("wte")}, 'compactions', compactions,
    'models', json(models), 'backgroundModels', json(background_models),
    'taskWte', {real("task_wte")}, 'overcounted', {_flag(_OVERCOUNTED)}, 'normWte', {real("task_norm")},
    'aboveNorm', {_flag(f"task_wte {_OVER} task_norm")},
    'phaseNormWte', {real("phase_norm")}, 'normProfile', norm_profile,
    'noNormReason', CASE WHEN phase_norm IS NULL THEN :why END,
    'phaseAboveNorm', {_flag(f"wte {_OVER} phase_norm AND NOT {_WHOLE_TURNS}")})"""

_PHASE = f"""json_object(
    'phase', phase, 'steps', steps, 'input', input, 'output', output, 'cacheRead', cache_read,
    'cacheWrite', cache_write, 'wte', {real("wte")}, 'compactions', compactions, 'models', json(models),
    'backgroundModels', json(background_models), 'overcounted', {_flag(_OVERCOUNTED)},
    'phaseNormWte', {real("phase_norm")}, 'normProfile', norm_profile,
    'noNormReason', CASE WHEN phase_norm IS NULL THEN :why END,
    'phaseAboveNorm', {_flag(f"wte {_OVER} phase_norm AND NOT {_WHOLE_TURNS}")})"""

#: The medians its steps are weighed against, while its cell has a norm: those its record was weighed against, which
#: leave it out, else the cell's for its main profile, else the cell's for every one.
_MEDIANS = f"""
medians AS (
    SELECT steps, wte_per_step FROM (
        SELECT steps_median AS steps, wte_per_step_median AS wte_per_step, 0 AS place
        FROM {spend_records.name} WHERE task_id = {_UUID}
        UNION ALL
        SELECT steps, wte_per_step, 1 + (profile = '') FROM {spend_step_medians.name}
        WHERE kind = +:kind AND size = :size AND profile IN ((SELECT max(main) FROM judged), ''))
    WHERE EXISTS (SELECT 1 {_CELL} AND phase = '{spend.WHOLE}' AND profile = '')
    ORDER BY place LIMIT 1)"""

#: `task`: the task's own row. `totals`: what its record counts and weighs (`spend_records`), and `medians`.
_REPLY = (
    f"WITH {_STAYS},{_BOUNDS},{_FIXES},{_NOTED},{_REPORT},{_WEIGHED},{_MEDIANS} "
    f"SELECT json_object('items', json_group_array({_ROW} ORDER BY ord), "
    f"'phases', json_group_array({_PHASE} ORDER BY ord), "
    "'task', json((SELECT json_array(id, key, title, nullif(kind, ''), size, completed_on) FROM tasks WHERE key = :task)), "
    f"'medians', json((SELECT json_array(steps, wte_per_step) FROM medians)), "
    f"'totals', json_array(({SESSIONS_OF.format(task=_UUID)}), coalesce(sum(steps), 0), "
    f"{real('round(coalesce(max(task_wte), 0), 6)')}, {real('round(max(task_norm), 6)')}, max(main))) FROM judged"
)


def reply(
    engine: Engine,
    task: str,
    *,
    phase_machine: str | None,
    cutoff: float | None,
    cell: tuple[str, int] | None,
    since: float,
) -> str:
    """The phase rows of `task` (`items`, `phases`), weighed against the medians of `cell` where its newest task finished
    at or after `since`, with its `task` row and `totals`, as JSON. `phase_machine` is the machine whose states are phases,
    and two events from before `cutoff` that hold spend mark the task's figures as reading high."""
    kind, size = cell or (None, None)
    params = {"task": task, "machine": phase_machine, "kind": kind, "size": size, "since": stored(since)}
    params |= {"cutoff": None if cutoff is None else stored(cutoff), "why": spend.why_no_norm(cell)}
    with engine.connect() as db:
        return db.exec_driver_sql(_REPLY, params).scalar_one()
