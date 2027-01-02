"""The Task read model's tables. Only this package imports them (the `readmodel-table-private` import contract), so
every row is written with its Events and read through `ReadModel`."""

import uuid
from typing import get_args

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Column,
    ForeignKey,
    Index,
    Integer,
    String,
    Table,
    Text,
    UniqueConstraint,
    column,
    false,
    table,
    text,
)

from starpulse.contracts.tasks.classification import ALLOWED, CHECKED
from starpulse.contracts.values.store_values import ProofType
from starpulse.event_log.schema.tables import (  # the read model keys tasks to milestones, so it shares their metadata
    UtcDateTime,
    machine_constraints,
    metadata,
    one_of,
    uuid_id,
)

#: One row per Task: StarPulse's own fields as typed columns, the claim, the criteria and the card's derived fields. `seq` is the position of the
#: last Event folded in, or a later one a restate of the pull requests took: the cursor a delta read resumes from.
tasks = Table(
    "tasks",
    metadata,
    #: The key, the handle a person types. It and the `id` column keep the Task model's names, `id` and `uuid`, as their
    #: column keys, so a statement and its parameters use those while the table stores `key` and `id`; a result row is
    #: keyed by the stored name, so a read by name labels both.
    Column("key", String, key="id", nullable=False),
    #: The key's label (`TASK` in `TASK-012.1`), its number's leading zeros (`0`), the number (12) and what follows it
    #: (`.1`, "" for none). The label is not one of the task's `labels`. Triggers hold `key` and these four equal: a
    #: writer gives them (`contracts.tasks.keys.key_parts`), and one that gives the key alone has it split into them.
    Column("key_label", String, nullable=False, server_default=""),
    Column("key_zeros", String, nullable=False, server_default=""),
    Column("key_number", Integer, nullable=False, server_default="0"),
    Column("key_suffix", String, nullable=False, server_default=""),
    Column("seq", Integer, nullable=False),
    Column("version", Integer, nullable=False),
    Column("created_on", UtcDateTime, nullable=False),
    Column("updated_on", UtcDateTime, nullable=False),
    #: When the Task entered the lane it holds: its creation, or its last lane change. A write that keeps the lane keeps it.
    Column("entered_on", UtcDateTime, nullable=False, server_default="1970-01-01 00:00:00.000000"),
    #: When the Task was last archived, a Done one included; None while it is not. `updated_on` moves with every write, this only
    #: with `Archived`. A Task not Done that is archived holds the final state, which is all that says it is archived.
    Column("archived_on", UtcDateTime, nullable=True),
    Column("title", Text, nullable=False),
    Column("type", String, nullable=False),
    Column("priority", String, nullable=True),
    #: The `id` of the Task's milestone, null for a Task with none or one naming a milestone no row holds.
    Column("milestone_id", String, ForeignKey("milestones.id", ondelete="SET NULL"), nullable=True),
    #: The `machine_states` row of the lane the Task held before its last lane change; null for a Task that never changed lane.
    Column("previous_id", String(36), ForeignKey("machine_states.id", deferrable=True, initially="DEFERRED")),
    #: The Task's classification (`starpulse.contracts.tasks.classification`); null until a create, an edit or a migration step sets it.
    Column("kind", String, nullable=True),
    Column("size", Integer, nullable=True),
    Column("model", String, nullable=True),
    Column("effort", String, nullable=True),
    #: The Task's Start Criteria (`starpulse.contracts.tasks.events.StartCriterion`), empty when nothing gates it.
    Column("start_criteria", JSON, nullable=False, server_default="[]"),
    #: What the Task's park for the operator asks (`starpulse.contracts.tasks.operator_ask.OperatorAsk`); null until one does.
    Column("ask", JSON, nullable=True),
    #: The mark of a Task the task actor gave up on (`starpulse.contracts.tasks.operator_ask.StuckMark`); null otherwise.
    Column("stuck", JSON, nullable=True),
    #: The Task's routing data (`starpulse.contracts.tasks.routing`), null until a create, an edit or
    #: a migration step sets it. `frozen` is set by the freeze Events alone.
    Column("impact", String, nullable=True),
    Column("urgency", String, nullable=True),
    Column("tier", String, nullable=True),
    Column("source", String, nullable=True),
    Column("created_by", String, nullable=True),
    #: Who last changed the row (`contracts.requests.writer`), "" when no one is known.
    Column("updated_by", String, nullable=False, server_default=""),
    #: The Task's named risks (`starpulse.contracts.tasks.risk.Risk`); null until a writer lists them, even none.
    Column("risks", JSON(none_as_null=True), nullable=True),
    Column("frozen", JSON, nullable=True),
    #: A Task's actor's memory and its aliases.
    Column("actor_memory", JSON, nullable=False, server_default="{}"),
    Column("aliases", JSON, nullable=False, server_default="[]"),
    #: How many times a plan was rewritten after work began: each `PlanRevised` takes the next number.
    Column("plan_revisions", Integer, nullable=False, server_default="0"),
    #: The closed time the Task spent in each state, by state key: `{seconds, stays}`, a stay's length added when the Task
    #: leaves the state; the stay it holds is not one yet.
    Column("state_times", JSON, nullable=False, server_default="{}"),
    #: When the Task reached an end state other than the archive, kept once it is archived from Done; else null.
    Column("completed_on", UtcDateTime, nullable=True),
    #: The session each claim pinned to the Task, once, at its first pin, oldest first: `[{session, pinned_at}]`.
    Column("pins", JSON, nullable=False, server_default="[]"),
    #: The lane request the task actor has yet to answer (`{kind, by, reason, lane, version, at}`, `version` the row version
    #: that made it), null once it is settled or a newer one replaces it.
    Column("lane_request", JSON, nullable=True),
    #: The red seed that reopened the task (`{check, commit, pipeline, cleared}`, `cleared` the green seed's `{commit, pipeline}`
    #: once one cleared it), null before a seed reopened it and once it is Done again.
    Column("seed", JSON, nullable=True),
    Column("description", Text, nullable=False),
    Column("plan", Text, nullable=False),
    Column("notes", Text, nullable=False),
    Column("final_summary", Text, nullable=False),
    Column("labels", JSON, nullable=False),
    Column("references", JSON, nullable=False),
    Column("documentation", JSON, nullable=False),
    Column("modified_files", JSON, nullable=False),
    #: Frozen since revision 0092, which carried it into `comments`: kept only for the release before it, so a new row holds [].
    Column("comments", JSON, nullable=False),
    #: The item's stored UUID (the key for a stream that has none): the stream's `subject_id`.
    Column("id", String, key="uuid", primary_key=True),
    #: The card's derived field, restated when it changes so a list reads it with no resolver pass: its pull requests as
    #: `[{repo, number, state}]`.
    Column("prs", JSON, nullable=False, server_default="[]"),
    *(one_of("tasks", field, allowed) for field, allowed in (ALLOWED | CHECKED).items()),
    Index("ux_tasks_id", "id", unique=True),
    Index("ix_tasks_seq", "seq"),
    Index("ix_tasks_lower_id", text("lower(key)")),
    #: One task a label and number; a label matches in any case, as a key does.
    Index(
        "ux_tasks_key_parts",
        text("lower(key_label)"),
        "key_number",
        "key_suffix",
        unique=True,
        sqlite_where=text("key_label != ''"),
    ),
    #: A live Task is one never archived, or rehydrated since: `archived_on` is null. Its partial indexes serve the live reads.
    Index("ix_tasks_live_id", "id", sqlite_where=text("archived_on IS NULL")),
    Index("ix_tasks_live_milestone", "milestone_id", sqlite_where=text("archived_on IS NULL")),
    #: A milestone's task counts, archived ones included, are answered from here with no Task row read.
    Index("ix_tasks_milestone", "milestone_id", "uuid", "archived_on", sqlite_where=text("milestone_id IS NOT NULL")),
    #: Holds all a count of tasks by time reads before it reaches each board row (`machine.history`).
    Index("ix_tasks_entered", "entered_on", "uuid"),
    Index("ix_tasks_archived_on", "archived_on", sqlite_where=text("archived_on IS NOT NULL")),
    Index("ix_tasks_live_set", "updated_on", "uuid", sqlite_where=text("archived_on IS NULL")),
    #: The tasks listing an alias, so reading the aliases or finding a task by one costs no scan of every Task.
    Index("ix_tasks_aliased", "id", "aliases", sqlite_where=text("aliases != '[]'")),
    Index("ix_tasks_source", "source"),
    #: A create's check for an open task of its title. A search counts the unarchived Tasks, finished ones among them,
    #: from it alone: it holds the columns a search matches, and `archived_on`, without which SQLite reads the row.
    Index(
        "ix_tasks_live_title", "title", "uuid", "id", "labels", "archived_on", sqlite_where=text("archived_on IS NULL")
    ),
    #: No query reads it now; the next migration of `tasks` may drop it.
    Index("ix_tasks_cell", "id", "kind", "size", "labels"),
    #: The spend norm pass scans the finished tasks from it alone, reading no Task row, for those with no record.
    Index("ix_tasks_completion", "uuid", "completed_on"),
)
#: The archive in the order its pages read: newest change first, ties by id, so a short page walks the index with no sort.
#: It holds what a label, a search and a finished count match on too, so none reads the row of a Task it rejects or counts.
Index(
    "ix_tasks_archived_updated",
    tasks.c.updated_on.desc(),
    tasks.c.id,
    tasks.c.labels,
    tasks.c.title,
    tasks.c.uuid,
    tasks.c.entered_on,
    tasks.c.archived_on,
    tasks.c.completed_on,
    sqlite_where=text("archived_on IS NOT NULL"),
)
#: The same order within each milestone, for one milestone's pages and count.
Index(
    "ix_tasks_archived_milestone",
    tasks.c.milestone_id,
    tasks.c.updated_on.desc(),
    tasks.c.id,
    tasks.c.archived_on,
    sqlite_where=text("archived_on IS NOT NULL"),
)

#: The views over the machine rows that hold a Task's place. `task_lanes` is each Task's current board row, whose state is
#: its lane: an insert into it moves the lane. `task_phases` is the phase, substate and skill flow of each working Task.
lanes = table("task_lanes", column("task_id"), column("state_id"), column("entered_on"))
phases = table("task_phases", column("task_id"), column("phase_id"), column("substate_id"), column("skill_id"))


def lane_of(task: str) -> str:
    """The SQL of the lane state of the Task whose UUID `task` is, null for a Task with none."""
    return f"(SELECT state_id FROM {lanes.name} WHERE task_id = {task})"


def placed(column_name: str, task: str) -> str:
    """The SQL of `column_name` of `task_phases` for the working Task whose UUID `task` is, null for any other."""
    # the view costs each row it is asked of, so only a Task in the working lane asks it
    held = f"(SELECT {column_name} FROM {phases.name} WHERE task_id = {task})"
    return f"CASE WHEN {lane_of(task)} = (SELECT state_id FROM working_lane) THEN {held} END"


#: What `ix_machine_tasks_newest_step` holds of a row's `trail`: a statement reads the index only when it spells them so.
NEWEST_AT = "CAST(round(json_extract(trail, '$[#-1].at') * 1000000) AS INTEGER)"
NEWEST_EVENT = "json_extract(trail, '$[#-1].event')"

#: One row per (machine, task): the state the task holds on that lifecycle machine, how many steps put it there, its
#: newest steps and when the machine last placed it; the task's own details are read from the tasks table. `trail` is
#: the JSON a list sends, each step's `state`, `event`, `at` and `id`; `step_data` holds what each step carried, in the
#: same order, for the server's readers alone.
machine_tasks = Table(
    "machine_tasks",
    metadata,
    Column("id", String, primary_key=True, default=lambda: str(uuid.uuid7())),
    Column("machine_id", String(36), nullable=False),
    Column("state_id", String(36), nullable=False),
    #: The machine version active when the step that placed the row was recorded, null where the machine had none.
    Column("machine_version_id", String),
    Column("steps", Integer, nullable=False),
    Column("trail", Text, nullable=False),
    Column("step_data", JSON(none_as_null=True)),
    Column("active_on", UtcDateTime, nullable=False),
    #: What the row's subject is: a `task`, named by `task_id`, which goes with its task's row, or a `run` (a harness
    #: session, an alert, a run of a machine that places runs), named by `run` and no task's own.
    Column("subject_kind", String, nullable=False),
    Column("task_id", String, ForeignKey(tasks.c.uuid, ondelete="CASCADE", deferrable=True, initially="DEFERRED")),
    Column("run", String),
    #: When the task left this placement; null while the row is current.
    Column("left_on", UtcDateTime),
    #: When the task entered the state the row holds.
    Column("entered_on", UtcDateTime),
    #: The parent machine's state that opened a linked step machine's row, which picks its place on the task's path.
    Column("parent_state_id", String(36), ForeignKey("machine_states.id", deferrable=True, initially="DEFERRED")),
    Index("ix_machine_tasks_current", "machine_id", "state_id", "task_id", sqlite_where=text("left_on IS NULL")),
    CheckConstraint(
        "(subject_kind = 'task' AND task_id IS NOT NULL AND run IS NULL)"
        " OR (subject_kind = 'run' AND run IS NOT NULL AND task_id IS NULL)",
        name="ck_machine_tasks_subject",
    ),
    *machine_constraints(),
    UniqueConstraint("machine_id", "task_id"),
    UniqueConstraint("machine_id", "run"),
    Index("ix_machine_tasks_machine_active", "machine_id", "active_on"),
    Index("ix_machine_tasks_active", "active_on"),
    #: When a row's newest step was taken, its state and its event (`machine.history`).
    Index("ix_machine_tasks_newest_step", "machine_id", text(NEWEST_AT), "id", "state_id", text(NEWEST_EVENT)),
    #: Holds all a count of rows by machine and state reads.
    Index("ix_machine_tasks_machine_state", "machine_id", "state_id", "active_on", "task_id"),
    #: Only a task's rows: a run's null `task_id` would be most of the index, and a reader of one task's rows wants none of them.
    Index("ix_machine_tasks_task_id", "task_id", sqlite_where=text("task_id IS NOT NULL")),
)

#: One row per Acceptance Criterion, numbered from 1. A pushback's has no number, so no record lists it among them.
criteria = Table(
    "task_acceptance_criteria",
    metadata,
    Column("id", String, primary_key=True, default=lambda: str(uuid.uuid7())),
    Column("task_id", String, ForeignKey(tasks.c.uuid, ondelete="CASCADE"), nullable=False),
    Column("n", Integer, nullable=True),
    Column("text", Text, nullable=False),
    UniqueConstraint("task_id", "n"),
)

#: What proves a criterion, which is met when all its proofs are, numbered from 1. A Task's record draws the lowest.
proofs = Table(
    "task_proofs",
    metadata,
    Column("id", String, primary_key=True, default=lambda: str(uuid.uuid7())),
    Column("task_acceptance_criterion_id", String, ForeignKey(criteria.c.id, ondelete="CASCADE"), nullable=False),
    Column("n", Integer, nullable=False),
    Column("type", String, nullable=False),
    Column("met", Boolean, nullable=False),
    Column("evidence", Text, nullable=False),
    #: The machine and the event of an `EVENT` proof, blank for any other.
    Column("machine", String, nullable=False, server_default=""),
    Column("event", String, nullable=False, server_default=""),
    #: A `PUSHBACK` proof's Start Criteria entry and its place in that list, both null for any other.
    Column("place", Integer, nullable=True),
    Column("entry", JSON, nullable=True),
    one_of("task_proofs", "type", get_args(ProofType)),
    UniqueConstraint("task_acceptance_criterion_id", "n"),
)

#: One row per comment, numbered from 1 in the order the Task's History added them, so a new comment writes one row.
#: A Task that takes its UUID late moves its comments before its new row is written, so their foreign key is checked at
#: the commit.
comments = Table(
    "task_comments",
    metadata,
    Column("id", String, primary_key=True, default=lambda: str(uuid.uuid7())),
    Column(
        "task_id",
        String,
        ForeignKey(tasks.c.uuid, ondelete="CASCADE", deferrable=True, initially="DEFERRED"),
        nullable=False,
    ),
    Column("n", Integer, nullable=False),
    Column("at", UtcDateTime, nullable=False),
    Column("actor", String, nullable=False),
    Column("text", Text, nullable=False),
    #: The stamp an imported comment carried from its task file; None for a comment that carried none.
    Column("created", String),
    UniqueConstraint("task_id", "n"),
    #: Whether it is where a park left the work and its next step.
    Column("park_note", Boolean, nullable=False, server_default=false()),
    #: The harness of the request that wrote it, "" for one no harness's request wrote.
    Column("harness", String, nullable=False, server_default=""),
)

#: The `dependency_kind` of a dependency no incident parked the task on.
PLAIN_KIND = "task"

#: The one list of what a Task waits on: a row per task it depends on (`kind` `task`) and per `event` or `milestone`
#: entry of its Start Criteria, held whole in `entry`. `n` is a dependency's place in the Task's list, or an entry's place
#: in its Start Criteria, so a read gives both lists back as written. Both ends are `tasks.id` and cascade, so deleting a
#: task deletes the rows that name it on either side, and `ix_task_waits_depends_on` finds a task's dependents with no
#: scan of the tasks. The checks wait for the commit: a Task that takes its UUID late moves the rows that name it before
#: its new row is written. Archiving a task keeps the rows that name it.
task_waits = Table(
    "task_waits",
    metadata,
    Column("id", String, primary_key=True, default=lambda: str(uuid.uuid7())),
    Column(
        "task_id",
        String,
        ForeignKey(tasks.c.uuid, ondelete="CASCADE", deferrable=True, initially="DEFERRED"),
        nullable=False,
    ),
    Column("kind", String, nullable=False),
    Column("n", Integer, nullable=False),
    #: Whether the wait has cleared. Each save of either end restates a dependency's: finished, archived or in a done
    #: state.
    Column("met", Boolean, nullable=False, server_default=false()),
    Column(
        "depends_on_task_id",
        String,
        ForeignKey(tasks.c.uuid, ondelete="CASCADE", deferrable=True, initially="DEFERRED"),
        nullable=True,
    ),
    #: `dependency_kind` and `source` tell an incident's park from a plain dependency.
    Column("dependency_kind", String, nullable=False, server_default=PLAIN_KIND),
    Column("source", String, nullable=True),
    Column("entry", JSON, nullable=True),
    UniqueConstraint("task_id", "depends_on_task_id"),
    CheckConstraint("(kind = 'task') = (depends_on_task_id IS NOT NULL)", name="ck_task_waits_target"),
    Index("ix_task_waits_depends_on", "depends_on_task_id"),
)

#: One row per non-blocking relation: `task_id` follows `related_task_id` (`FOLLOWS`) or was caused by it (`CAUSED_BY`),
#: at most one of each per Task. Both columns name a Task, so the second takes the API's `relatedTaskId`. Deleting either
#: Task removes the row; archiving keeps it. The checks wait for the commit, as `task_waits`' do.
task_relations = Table(
    "task_relations",
    metadata,
    uuid_id(),
    *(
        Column(
            name,
            String,
            ForeignKey(tasks.c.uuid, ondelete="CASCADE", deferrable=True, initially="DEFERRED"),
            nullable=False,
        )
        for name in ("task_id", "related_task_id")
    ),
    Column("type", String, nullable=False),
    UniqueConstraint("task_id", "related_task_id", "type"),
    CheckConstraint("type IN ('FOLLOWS', 'CAUSED_BY')", name="ck_task_relations_type"),
    CheckConstraint("task_id != related_task_id", name="ck_task_relations_self"),
    *(
        Index(f"ux_task_relations_{kind.lower()}", "task_id", unique=True, sqlite_where=text(f"type = '{kind}'"))
        for kind in ("FOLLOWS", "CAUSED_BY")
    ),
    Index("ix_task_relations_related", "related_task_id"),
)

#: One row per acceptance criterion a Task waits for, beside the dependency it narrows. The criterion is named by its
#: `id`, so the wait follows it whatever number it takes. A criterion that goes takes every row of its dependency with
#: it, so that dependency waits on the whole task again.
wait_criteria = Table(
    "task_wait_criteria",
    metadata,
    Column("id", String, primary_key=True, default=lambda: str(uuid.uuid7())),
    Column("task_wait_id", String, ForeignKey(task_waits.c.id, ondelete="CASCADE"), nullable=False),
    Column("task_acceptance_criterion_id", String, ForeignKey(criteria.c.id, ondelete="CASCADE"), nullable=False),
    UniqueConstraint("task_wait_id", "task_acceptance_criterion_id"),
    Index("ix_task_wait_criteria_criterion", "task_acceptance_criterion_id"),
)

#: The highest number each task key prefix has issued, the prefix in lower case: a new task takes the next, so a number a
#: dropped or pruned task held is never issued again. A stored key or alias above it raises it (`rows.raise_counters`).
task_counters = Table(
    "task_counters",
    metadata,
    uuid_id(),
    Column("prefix", String, nullable=False, unique=True),
    Column("last_number", Integer, nullable=False),
)
