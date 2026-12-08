"""The Task read model's tables. Only this package imports them (the `readmodel-table-private` import contract), so
every row is written by the projector and read through `ReadModel`."""

import uuid

from sqlalchemy import (
    JSON,
    Boolean,
    Column,
    Float,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    UniqueConstraint,
    text,
)

metadata = MetaData()

#: One row per Task: StarPulse's own fields as typed columns, the claim, the criteria and the card's derived fields. `seq` is the position of the
#: last Event folded in, which is the cursor a delta read resumes from.
tasks = Table(
    "tasks",
    metadata,
    #: The key, the handle a person types. It and the `id` column keep the Task model's names, `id` and `uuid`, as their
    #: column keys, so a statement and its parameters use those while the table stores `key` and `id`; a result row is
    #: keyed by the stored name, so a read by name labels both.
    Column("key", String, key="id", nullable=False),
    Column("seq", Integer, nullable=False),
    Column("version", Integer, nullable=False),
    Column("created_at", Float, nullable=False),
    Column("updated_at", Float, nullable=False),
    #: When the Task entered the lane it holds: its creation, or its last lane change. A write that keeps the lane keeps it.
    Column("entered_at", Float, nullable=False, server_default="0"),
    #: When the Task was last archived; None while it is not. `updated_at` moves with every write, this only with `Archived`.
    Column("archived_at", Float, nullable=True),
    Column("title", Text, nullable=False),
    Column("type", String, nullable=False),
    Column("state", String, nullable=False),
    #: The id of the `machine_states` row the Task's lane is, null for a lane the Board machine lacks. It names no foreign
    #: key: a machine write replaces the rows under the same ids. `state` stays the label the Task shows.
    Column("state_id", String(36), nullable=True),
    Column("priority", String, nullable=False),
    #: The `id` of the Task's milestone, null for a Task with none or one naming a milestone no row holds.
    Column("milestone_id", String, nullable=True),
    Column("assignee", String, nullable=False),
    Column("legacy", Text, nullable=False, server_default=""),
    #: The lane the Task held before its last lane change; empty for a Task that never changed lane.
    Column("previous", String, nullable=False, server_default=""),
    #: The id of the `machine_states` row `previous` is, null for none or a lane the Board machine lacks.
    Column("previous_id", String(36), nullable=True),
    #: The Task's classification (`starpulse.contracts.classification`); null until a create, an edit or a migration step sets it.
    Column("kind", String, nullable=True),
    Column("size", Integer, nullable=True),
    Column("mode", String, nullable=True),
    #: The Task's Start Criteria (`starpulse.contracts.task_events.StartCriterion`), empty when nothing gates it.
    Column("start_criteria", JSON, nullable=False, server_default="[]"),
    #: What the Task's park for the operator asks (`starpulse.contracts.operator_ask.OperatorAsk`); null until one does.
    Column("ask", JSON, nullable=True),
    #: The Task's routing data (`starpulse.contracts.routing`), null until a create, an edit or
    #: a migration step sets it. `frozen` is set by the freeze Events alone.
    Column("profile", String, nullable=True),
    Column("impact", String, nullable=True),
    Column("urgency", String, nullable=True),
    Column("tier", String, nullable=True),
    Column("source", String, nullable=True),
    Column("follows", String, nullable=True),
    Column("created_by", String, nullable=True),
    Column("frozen", JSON, nullable=True),
    Column("released", JSON, nullable=True),
    #: A Task's creation answers, the dependencies it needs, its actor's memory, its batch members and its aliases.
    Column("adr_needed", Text, nullable=False, server_default=""),
    Column("duplicate_search", Text, nullable=False, server_default=""),
    Column("duplicate_resolution", Text, nullable=False, server_default=""),
    Column("dependency_needs", JSON, nullable=False, server_default="[]"),
    Column("actor_memory", JSON, nullable=False, server_default="{}"),
    Column("members", JSON, nullable=False, server_default="{}"),
    Column("aliases", JSON, nullable=False, server_default="[]"),
    Column("archived", Boolean, nullable=False),
    Column("description", Text, nullable=False),
    Column("plan", Text, nullable=False),
    Column("notes", Text, nullable=False),
    Column("final_summary", Text, nullable=False),
    Column("labels", JSON, nullable=False),
    Column("dependencies", JSON, nullable=False),
    Column("references", JSON, nullable=False),
    Column("documentation", JSON, nullable=False),
    Column("modified_files", JSON, nullable=False),
    #: Frozen since revision 0092, which carried it into `comments`: kept only for the release before it, so a new row holds [].
    Column("comments", JSON, nullable=False),
    #: The item's stored UUID (the key for a stream that has none): the stream's `subject_id`.
    Column("id", String, key="uuid", primary_key=True),
    #: The card's derived fields, restated when they change so a list reads them with no resolver pass: the phase, substate
    #: and skill flow a working task holds in the machines (null off the working lane), its pull requests as `[{repo, number,
    #: state}]`.
    Column("phase", String),
    Column("substate", String),
    Column("skill", String),
    Column("prs", JSON, nullable=False, server_default="[]"),
    Index("ux_tasks_id", "id", unique=True),
    Index("ix_tasks_seq", "seq"),
    Index("ix_tasks_lower_id", text("lower(key)")),
    Index("ix_tasks_live_id", "id", sqlite_where=text("archived = 0")),
    Index("ix_tasks_live_state", "state_id", "id", sqlite_where=text("archived = 0")),
    Index("ix_tasks_live_milestone", "milestone_id", sqlite_where=text("archived = 0")),
    Index("ix_tasks_live_assignee", "assignee", sqlite_where=text("archived = 0")),
    Index("ix_tasks_archived_at", "archived_at", sqlite_where=text("archived = 1")),
    Index("ix_tasks_live_set", "archived", "state_id", "updated_at", sqlite_where=text("archived = 0")),
    #: The tasks listing a dependency, so finding a task's dependents reads this, not every row's long text before it.
    Index("ix_tasks_dependents", "id", "dependencies", sqlite_where=text("dependencies != '[]'")),
    #: The records `spend_splits` walks, so a task's split-out members cost no scan of every Task.
    Index("ix_tasks_members", "id", "members", sqlite_where=text("members != '{}'")),
    Index("ix_tasks_source", "source"),
)
#: The archive in the order its pages read: newest change first, ties by id, so a short page walks the index with no sort.
#: It holds the labels too, so a labelled page or count of the whole archive rejects a Task without reading its row.
Index(
    "ix_tasks_archived_updated",
    tasks.c.updated_at.desc(),
    tasks.c.id,
    tasks.c.labels,
    sqlite_where=text("archived = 1"),
)
#: The same order within each milestone, for one milestone's pages and count.
Index(
    "ix_tasks_archived_milestone",
    tasks.c.milestone_id,
    tasks.c.updated_at.desc(),
    tasks.c.id,
    sqlite_where=text("archived = 1"),
)

#: One row per name besides its key that a Task answers to: its stored UUID (`kind` uuid) and each alias it lists.
#: `task_id` is the Task's `id`.
board_keys = Table(
    "board_keys",
    metadata,
    Column("id", String, primary_key=True, default=lambda: str(uuid.uuid7())),
    Column("token", String, nullable=False, unique=True),
    Column("task_id", String, nullable=False),
    Column("kind", String, nullable=False),
    Index("ix_board_keys_task", "task_id"),
)

#: One row per (machine, task): the state the task holds on that lifecycle machine, how many steps put it there, its
#: newest steps and when the machine last placed it; the task's own details are read from the tasks table. `trail` is
#: the JSON a list sends, each step's `state`, `event`, `at` and `id`; `step_data` holds what each step carried, in the
#: same order, for the server's readers alone. `seq` is the `machine:events` position folded in, the cursor a `tasks` subscription resumes from.
machine_tasks = Table(
    "machine_tasks",
    metadata,
    Column("id", String, primary_key=True, default=lambda: str(uuid.uuid7())),
    Column("machine", String, nullable=False),
    Column("state", String, nullable=False),
    Column("steps", Integer, nullable=False),
    Column("trail", Text, nullable=False),
    Column("step_data", JSON(none_as_null=True)),
    Column("active_at", Float, nullable=False),
    Column("seq", Integer, nullable=False),
    #: The task's UUID, or the subject's own name for one with none, a run of a machine that places runs.
    Column("task_id", String, nullable=False),
    UniqueConstraint("machine", "task_id"),
    Index("ix_machine_tasks_machine_active", "machine", "active_at"),
    Index("ix_machine_tasks_seq", "seq"),
    Index("ix_machine_tasks_active", "active_at"),
    Index("ix_machine_tasks_task_id", "task_id"),
)

#: One row per Acceptance Criterion or Definition of Done item, numbered from 1 within its kind.
criteria = Table(
    "task_criteria",
    metadata,
    Column("id", String, primary_key=True, default=lambda: str(uuid.uuid7())),
    Column("task_id", String, ForeignKey(tasks.c.uuid, ondelete="CASCADE"), nullable=False),
    Column("kind", String, nullable=False),
    Column("n", Integer, nullable=False),
    Column("text", Text, nullable=False),
    Column("checked", Boolean, nullable=False),
    Column("evidence", Text, nullable=False),
    UniqueConstraint("task_id", "kind", "n"),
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
    Column("at", Float, nullable=False),
    Column("actor", String, nullable=False),
    Column("text", Text, nullable=False),
    #: The stamp an imported comment carried from its task file; None for a comment that carried none.
    Column("created", String),
    UniqueConstraint("task_id", "n"),
)

#: Each change the Board writer's feed published, numbered in the order it was folded; the rows behind the retained
#: window are pruned, so a cursor older than the first row reads the board again.
snapshot_deltas = Table(
    "snapshot_deltas",
    metadata,
    Column("id", String, primary_key=True, default=lambda: str(uuid.uuid7())),
    Column("seq", Integer, nullable=False, unique=True),
    Column("kind", String, nullable=False),
    Column("data", JSON, nullable=False),
)

SNAPSHOT_TABLES = (snapshot_deltas,)
