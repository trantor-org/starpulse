"""The named writes of the store, each a typed record. A worker sends it to the writer, whose twin of it is in
`program/src/writes.rs` and judges its rules there; a process that routes to no writer (an offline verb) judges with
the Python rules and applies the row it leaves itself."""

import json
import re
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any, ClassVar, Literal

import _starpulse_board
from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_serializer
from sqlalchemy import Connection, delete, insert, select
from sqlalchemy.dialects import sqlite

from starpulse.contracts.sessions.harness import Harness
from starpulse.contracts.tasks.keys import TaskKeys
from starpulse.contracts.values.store_values import ActionOutcome, CheckVerdict
from starpulse.event_log.schema.tables import (
    UtcDateTime,
    accounts,
    adapter_config,
    harness_config,
    harnesses,
    run_errors,
    scheduler_settings,
    scheduler_status,
    spend_norms,
    spend_record_phases,
    spend_records,
    spend_step_medians,
    spend_weights,
    ui_preferences,
)
from starpulse.event_log.state.settings import HarnessConfig, SchedulerSettings, UiPreferences

__all__ = [
    "ActivateMachine",
    "AddSpend",
    "AppendEvent",
    "BindSession",
    "ChangeProfile",
    "CloseRuns",
    "DiscardRun",
    "KeepCheckResults",
    "KeepDeclared",
    "EndWorkspace",
    "KeepWorkspace",
    "SpendMedian",
    "SpendRecord",
    "SpendRecordPhases",
    "SpendStepMedian",
    "SpendWeight",
    "CommentTask",
    "CreateMilestone",
    "CreateTasks",
    "EditTask",
    "JudgeTaskWrite",
    "KeepSpendNorm",
    "KeepFailedRun",
    "MarkSession",
    "OpenRun",
    "PatchHarnessConfig",
    "PatchUiPreferences",
    "PutAdapterConfig",
    "PutDocs",
    "PutHarnessConfig",
    "PutPolicy",
    "PutRoles",
    "PutRunError",
    "PutSchedulerSettings",
    "PutSchedulerStatus",
    "PutTaskKinds",
    "PutAnsweredTaskLink",
    "PutTaskLink",
    "PutTaskTypes",
    "PutUiPreferences",
    "WritePolicy",
    "RecordLane",
    "RememberTask",
    "RetireMachine",
    "RemoveTaskLink",
    "SavePulls",
    "SetHarness",
    "SetLimits",
    "SetQuietHours",
    "SetSessionCap",
    "StoreCardPulls",
    "UpdateMilestone",
    "Write",
    "WriteTogether",
    "scheduler_row",
]

#: The `slot` of the one row `scheduler_settings` and `ui_preferences` hold.
ONE_ROW = 1


def _stored(moment: datetime | float) -> str:
    """`moment` as a `UtcDateTime` column holds it, the form the writer writes as sent."""
    naive = UtcDateTime().process_bind_param(moment, None)
    assert naive is not None
    return naive.strftime("%Y-%m-%d %H:%M:%S.%f")


class Write(BaseModel):
    """One named write and its arguments. `repeatable` says that making it twice leaves what making it once does, so a
    caller whose writer went before answering may send it again."""

    # a number that is not one is sent as it is, so the writer refuses it rather than read it as null
    model_config = ConfigDict(extra="forbid", ser_json_inf_nan="constants")

    name: ClassVar[str]
    repeatable: ClassVar[bool] = False
    #: What a caller that holds this write back is answered until it is made with the rest; None for one never held.
    held: ClassVar[Any] = None

    def resent(self, answer: Any) -> Any:
        """The answer of a send repeated after the writer went before answering the first."""
        return answer

    def message(self) -> bytes:
        """The request line that asks the writer to make this write."""
        # one pass to bytes: a task save carries its body several times, and a dict for `json.dumps` doubles the cost
        return b'{"write":"%s","record":%s}\n' % (self.name.encode(), self.__pydantic_serializer__.to_json(self))

    def apply(self, db: Connection) -> Any:
        """Make the write in `db`'s open transaction and answer what it answers; raises a `ValueError` for a value it
        refuses, before writing."""
        raise NotImplementedError


def scheduler_row(db: Connection) -> SchedulerSettings:
    """The scheduler settings kept, the defaults while none is."""
    row = db.execute(select(scheduler_settings).where(scheduler_settings.c.slot == ONE_ROW)).mappings().first()
    if row is None:
        return SchedulerSettings()
    return SchedulerSettings.model_validate({name: row[name] for name in SchedulerSettings.model_fields})


class PutSchedulerSettings(Write):
    """Keep each of `changes`, a field of `SchedulerSettings`, leaving the others as they are. The writer takes only the
    switch, the full accounts and the account pick (`enabled*`, `full_accounts`, `account_*`); every other field has a
    write of its own."""

    name: ClassVar[str] = "put_scheduler_settings"
    repeatable: ClassVar[bool] = True
    changes: dict[str, Any]

    @field_serializer("changes", when_used="json")
    def _moment(self, changes: dict[str, Any]) -> dict[str, Any]:
        return {name: _stored(value) if isinstance(value, datetime) else value for name, value in changes.items()}

    def apply(self, db: Connection) -> None:
        merged = SchedulerSettings.model_validate({**scheduler_row(db).model_dump(), **self.changes})
        values = {name: getattr(merged, name) for name in self.changes}
        upsert = sqlite.insert(scheduler_settings).values(slot=ONE_ROW, **values)
        db.execute(upsert.on_conflict_do_update(index_elements=[scheduler_settings.c.slot], set_=values))


class PutSchedulerStatus(Write):
    """Keep `status` as the one the scheduler last published."""

    name: ClassVar[str] = "put_scheduler_status"
    repeatable: ClassVar[bool] = True
    status: dict[str, Any]

    def apply(self, db: Connection) -> None:
        upsert = sqlite.insert(scheduler_status).values(slot=ONE_ROW, status=self.status)
        db.execute(upsert.on_conflict_do_update(index_elements=[scheduler_status.c.slot], set_={"status": self.status}))


class SetQuietHours(Write):
    """Keep `window` (`start`, `end`, `timezone`) as the quiet hours, or with None clear them."""

    name: ClassVar[str] = "set_quiet_hours"
    repeatable: ClassVar[bool] = True
    window: Any


class SetHarness(Write):
    """Keep `harness` as the one the scheduler starts on; with `declared`, the config the file holds, it must be one that
    starts sessions under the config in force."""

    name: ClassVar[str] = "set_harness"
    repeatable: ClassVar[bool] = True
    harness: Any
    declared: dict[str, Any] | None


class SetSessionCap(Write):
    """Keep `cap` as `harness`'s session cap, or with None clear it."""

    name: ClassVar[str] = "set_session_cap"
    repeatable: ClassVar[bool] = True
    harness: Harness
    cap: Any


class SetLimits(Write):
    """Keep each of `limits` as that dimension's, or with None clear it; a dimension left out stays."""

    name: ClassVar[str] = "set_limits"
    repeatable: ClassVar[bool] = True
    limits: dict[str, Any]


class PatchUiPreferences(Write):
    """Keep `patch`'s fields of `UiPreferences` over the row, or with `judge_only` judge the row they would leave."""

    name: ClassVar[str] = "patch_ui_preferences"
    repeatable: ClassVar[bool] = True
    patch: dict[str, Any]
    judge_only: bool


class PatchHarnessConfig(Write):
    """Keep the harness config in force with `tiers` and each of `harnesses` in place of its own. With `judge_selected`
    the harness left selected, `selected` or else the stored one, must start sessions."""

    name: ClassVar[str] = "patch_harness_config"
    repeatable: ClassVar[bool] = True
    tiers: list[str] | None
    harnesses: list[dict[str, Any]]
    selected: str | None
    judge_selected: bool
    declared: dict[str, Any]


class PutUiPreferences(Write):
    """Keep `preferences` whole."""

    name: ClassVar[str] = "put_ui_preferences"
    repeatable: ClassVar[bool] = True
    preferences: UiPreferences

    def apply(self, db: Connection) -> None:
        values = self.preferences.model_dump(mode="json")
        upsert = sqlite.insert(ui_preferences).values(slot=ONE_ROW, **values)
        db.execute(upsert.on_conflict_do_update(index_elements=[ui_preferences.c.slot], set_=values))


class PutHarnessConfig(Write):
    """Keep exactly `rows`, one per harness."""

    name: ClassVar[str] = "put_harness_config"
    repeatable: ClassVar[bool] = True
    rows: list[HarnessConfig]

    def apply(self, db: Connection) -> None:
        # the rows are made again, so they read back in the order given; a harness already kept keeps its id
        held = dict(db.execute(select(harness_config.c.harness, harness_config.c.id)).tuples().all())
        db.execute(delete(harness_config))
        if self.rows:
            rows = [row.model_dump(mode="json") for row in self.rows]
            for row in rows:
                row["id"] = held.get(row["harness"]) or str(uuid.uuid7())
            db.execute(insert(harness_config), rows)


class PutAdapterConfig(Write):
    """Make this the row of adapter `adapter`, keeping its stored `enabled` or `settings` where None, if its kind can
    run the settings; a caller writing the store itself names both."""

    name: ClassVar[str] = "put_adapter_config"
    repeatable: ClassVar[bool] = True
    adapter: str
    enabled: StrictBool | None
    settings: dict[str, Any] | None
    #: What Python, which reads them, finds wrong with the settings' patterns; the writer refuses with it.
    unreadable: str = ""
    updated_on: float

    @field_serializer("updated_on", when_used="json")
    def _moment(self, updated_on: float) -> str:
        return _stored(updated_on)

    def apply(self, db: Connection) -> None:
        row = {"name": self.adapter, **self.model_dump(exclude={"adapter", "unreadable"})}
        upsert = sqlite.insert(adapter_config).values(row)
        db.execute(upsert.on_conflict_do_update(index_elements=[adapter_config.c.name], set_=row))


class KeepDeclared(Write):
    """Give each account, harness and adapter named a row if it has none, leaving a stored one as it is."""

    name: ClassVar[str] = "keep_declared"
    repeatable: ClassVar[bool] = True
    accounts: list[tuple[str, str]]
    """Each as `(harness, name)`."""
    harnesses: list[str]
    adapters: list[str]
    updated_on: float

    @field_serializer("updated_on", when_used="json")
    def _moment(self, updated_on: float) -> str:
        return _stored(updated_on)

    def apply(self, db: Connection) -> None:
        for harness, name in self.accounts:
            db.execute(sqlite.insert(accounts).values(harness=harness, name=name).on_conflict_do_nothing())
        for harness in self.harnesses:
            db.execute(sqlite.insert(harnesses).values(name=harness).on_conflict_do_nothing())
        for adapter in self.adapters:
            off = {"name": adapter, "enabled": False, "settings": {}, "updated_on": self.updated_on}
            db.execute(sqlite.insert(adapter_config).values(off).on_conflict_do_nothing())


class JudgeTaskWrite(Write):
    """Judge the write `actor` makes of `task` (None for a create) under the governing policies' rules, keeping nothing:
    `WriteInvalid` when they refuse it. `changes` name record fields, `comment` adding one. The writer judges before the
    batch and judges again when the task's row has moved. `board` is what the caller's board declares (`names`,
    `statuses`, `done`, `types`, `waiting`, `ready`, `entry`, `matrix`, `warn_actors`) and `conflicts` the forge's
    conflict verdict by `repo#number`, a read the writer leaves to its caller."""

    name: ClassVar[str] = "judge_task_write"
    repeatable: ClassVar[bool] = True
    task: str | None
    actor: str
    changes: dict[str, Any]
    board: dict[str, Any]
    conflicts: dict[str, str] = {}


class CreateTasks(Write):
    """File each of `tasks` in one transaction, each in a savepoint, so a refused one leaves the others, or with
    `all_or_none` files none: the writer draws its key, checks it, judges it under the board rules and stores it. The
    answer, per task, is `{task, again}` or `{refused, ...}`. `tasks` are the writer's `NewTask` records. It may be sent
    again: a task its session filed under the title since `since` is answered instead of a second one."""

    name: ClassVar[str] = "create_tasks"
    repeatable: ClassVar[bool] = True
    board: dict[str, Any]
    prefix: str
    cohort_milestone: bool
    since: float
    #: The validation profile's revision the tasks were checked at; the writer refuses the write once it moved.
    profile_revision: int
    working: str | None
    blockable: list[str]
    tasks: list[dict[str, Any]]
    # sent only when set: the writer refuses a field it does not know
    all_or_none: bool = Field(default=False, exclude_if=lambda off: not off)


class EditTask(Write):
    """Make a field edit or lane move of the stored task `task` over version `head` (None: as it stands, `request`
    saying what to check), from the change alone: the writer
    refuses it (`stale_version`) when the task moved past `head`, reads the task once, sets each of `changes` (a record
    field, its value as the column holds it), runs the entry effects, judges the board rules (none for a `ruleless`
    edit) over the result, saves what differs and queues the events that raise, `events` among them. `edit_refused`
    names a change the task does not take. The answer is `{version, warnings, declared}`, with `card` when `card` is set, or
    `{refused, ...}` for a wait the store refuses."""

    name: ClassVar[str] = "edit_task"
    held: ClassVar[Any] = {"warnings": []}
    board: dict[str, Any]
    task: str
    head: int | None
    #: As `CreateTasks.profile_revision`, compared only for an edit of a kind, type or description, which also names the
    #: `head` it was checked over; an edit of none of them carries 0.
    profile_revision: int
    actor: str
    by: str
    depth: str
    changes: dict[str, Any]
    append_notes: str | None = None
    comments: list[str] = []
    noted: bool = False
    events: list[tuple[str, dict[str, Any]]] = []
    plan_reason: str = ""
    unstarted: list[str] = []
    review: str | None = None
    answer: dict[str, Any] | None = None
    #: What met each Acceptance Criterion it numbers, which is checked with it. Sent only when set.
    met: dict[int, dict[str, Any]] = Field(default_factory=dict, exclude_if=lambda met: not met)
    withdraw_ask: bool = False
    clear_stops: bool = False
    drop_waits: list[str] = []
    ruleless: bool = False
    #: The machine event a move is made by.
    event: str = ""
    #: Whether the edit is the reopen verb's, whose reason the comment cap does not bind. Sent only when set.
    reopens: bool = Field(default=False, exclude_if=lambda off: not off)
    #: Whether the edit is the move verb's: its move is from the lane the History holds, and it drops no ask.
    moves: bool = False
    #: Whether the edit takes the task off the board (an archive, retire or complete) or brings it back (a restore), and
    #: the status an archive moves a task outside Done into. Sent only when set: the writer refuses a field it does not
    #: know.
    archived: bool | None = Field(default=None, exclude_if=lambda unset: unset is None)
    final_status: str | None = Field(default=None, exclude_if=lambda unset: unset is None)
    waits: dict[str, list[str]] = {}
    #: What an API edit that keeps its lane asks the writer to check, its refusals `{refused, ...}`. Sent only when set.
    request: dict[str, Any] | None = Field(default=None, exclude_if=lambda unset: unset is None)
    #: A park the writer judges and plans over the task, answering what the task was before it in `parked`, its
    #: refusals `{refused, ...}`. Sent only when set.
    park: dict[str, Any] | None = Field(default=None, exclude_if=lambda unset: unset is None)
    #: A lane move, or one asked of the task actor, the writer judges and plans over the task, answering the request it
    #: records in `parked`, its refusals `{refused, ...}`. Sent only when set.
    moving: dict[str, Any] | None = Field(default=None, exclude_if=lambda unset: unset is None)
    #: A reopen the writer judges and plans over the task, answering the status it lands in in `parked`, its refusals
    #: `{refused, ...}`. Sent only when set.
    reopening: dict[str, Any] | None = Field(default=None, exclude_if=lambda unset: unset is None)
    #: Asks for the task's card as the edit leaves it, answered in `card`: the key of the lane whose card draws its ask,
    #: empty on a board with none. Sent only when set.
    card: str | None = Field(default=None, exclude_if=lambda unset: unset is None)
    #: The read model's SQL of the `card` and of the `editable` values an etag hashes, which an edit that answers the card
    #: or checks an etag needs. Sent only when set.
    queries: dict[str, str] | None = Field(default=None, exclude_if=lambda unset: unset is None)


class WriteTogether(Write):
    """Make each of `writes`, a `{write, record}` as its own request line holds it, in one transaction. The answer is
    `{answers}`, or `{at, refused}` or `{at, invalid}` for the first one the store refuses, which keeps none of them."""

    name: ClassVar[str] = "write_together"
    writes: list[dict[str, Any]]

    @classmethod
    def of(cls, writes: Sequence[Write]) -> WriteTogether:
        return cls(writes=[{"write": one.name, "record": one.model_dump(mode="json")} for one in writes])


class CommentTask(Write):
    """Add each of `texts` to the comments of `task` as `actor`, reading nothing else of it. The answer is whether it
    did, or `{card}` when `card` asks for it: an archived task or one with no row takes none. Never sent again, as a second
    send would add a second comment."""

    name: ClassVar[str] = "comment_task"
    held: ClassVar[Any] = True
    task: str
    texts: list[str]
    actor: str
    by: str
    depth: str
    #: As `EditTask.card` and `EditTask.queries`.
    card: str | None = Field(default=None, exclude_if=lambda unset: unset is None)
    queries: dict[str, str] | None = Field(default=None, exclude_if=lambda unset: unset is None)


class RememberTask(Write):
    """Keep `memory` as the task actor's whole memory of `task`; the answer is whether a row holds the task."""

    name: ClassVar[str] = "remember_task"
    repeatable: ClassVar[bool] = True
    task: str
    memory: dict[str, Any]
    actor: str
    by: str
    depth: str


class AppendEvent(Write):
    """Queue `fields` as event `event_id` of `stream` and, for a machine event, keep its history rows and place it on its
    task's machine row and card in the same transaction; an event the outbox still holds is only answered. The answer is
    `[cursor, whether this write queued it]`.
    `task_keys` is the pattern a whole task key matches, None for any; `edge` the `(from, to)` a state-only machine's
    event took."""

    name: ClassVar[str] = "append_event"
    repeatable: ClassVar[bool] = True
    stream: str
    event_id: str
    fields: dict[str, Any]
    task_keys: str | None = None
    edge: tuple[str, str] | None = None

    @classmethod
    def of(
        cls,
        stream: str,
        event_id: str,
        fields: dict[str, Any],
        keys: TaskKeys | None,
        edge: tuple[str, str] | None = None,
    ) -> AppendEvent:
        """The append that places only a task `keys` names."""
        pattern = None
        if keys is not None:
            pattern = ("(?i)" if keys.key.flags & re.IGNORECASE else "") + keys.key.pattern
        return cls(stream=stream, event_id=event_id, fields=fields, task_keys=pattern, edge=edge)

    def resent(self, answer: Any) -> Any:
        """The first send may have queued the event and its caller never heard, so what follows it is still to run."""
        return [answer[0], True]

    def apply(self, db: Connection) -> None:
        from starpulse.event_log.log.event_log import IN_APPEND, _savepoint, insert_event  # noqa: PLC0415 - imports this

        _, inserted = insert_event(db, self.stream, self.fields, self.event_id)
        if inserted and (build := IN_APPEND.get(self.stream)):
            _savepoint(db, self.event_id, build(), db, self.event_id, self.fields)


class RecordLane(Write):
    """Keep `task`'s move into lane `status` at `at` and, when it is written, queue the lane entry `event` under the same
    id; a move that repeats the last lane or one the history holds writes nothing. The answer is whether it wrote."""

    name: ClassVar[str] = "record_lane"
    repeatable: ClassVar[bool] = True
    held: ClassVar[Any] = True
    event_id: str
    task: str
    status: str
    at: float
    actor: str | None
    event: dict[str, Any] | None


class SavePulls(Write):
    """Save each of `pulls`, a pull request as the GitHub adapter reads it (`repo`, `number`, `state`, `updatedAt`, its
    working `fields` and `detail`), unless the rules that guard what a save may undo refuse it or the store holds it as it
    is, and point the links naming it at its row. The answer is the `[repo, number]` of each it kept; one sent again after
    the writer went before answering names every pull request, which its caller then takes as saved."""

    name: ClassVar[str] = "save_pulls"
    repeatable: ClassVar[bool] = True
    pulls: list[dict[str, Any]]

    def resent(self, answer: Any) -> Any:
        return [[pull["repo"], pull["number"]] for pull in self.pulls]


class StoreCardPulls(Write):
    """Set the pull requests each task's row draws on its card (`prs`, by task key)."""

    name: ClassVar[str] = "store_card_pulls"
    repeatable: ClassVar[bool] = True
    prs: dict[str, list[dict[str, Any]]]


class BindSession(Write):
    """Bind `session` of `harness` to `task`, bound at `at`, unless it is bound already; a `dispatch`
    (`dispatch_name`, `replaces`, `rebind`, `dispatched_on`) is also the session's newest, which a session bound to the same task takes in place
    of its last. `reason` is why the session started, of which a session keeps the first. With `under`, `session` is only
    listed on the row of that issued id, as the harness's own id for it. `account` is the one a launch ran it on, and
    `terminal` the adapter and handle it opened it through."""

    name: ClassVar[str] = "bind_session"
    repeatable: ClassVar[bool] = True
    harness: str
    session: str
    task: str
    at: float
    reason: str | None
    dispatch: dict[str, Any] | None
    under: str | None = None
    account: str | None = None
    terminal: str | None = None
    model: str | None = None
    effort: str | None = None


class ChangeProfile(Write):
    """Note that `session` of `harness` is seen to run on `model` and `effort` at `at`: a field its row knows that
    differs is appended to its history with `reason` and becomes its pair; a None field is left as it is. The answer is
    `{"task": key}` for a changed pair, its task's UUID, else `{"task": None}`."""

    name: ClassVar[str] = "change_profile"
    repeatable: ClassVar[bool] = True
    harness: str
    session: str
    model: str | None
    effort: str | None
    reason: str
    at: float
    asked: bool = False
    started: bool = False


class MarkSession(Write):
    """Note that `task`'s live session was nudged at `nudged`, that the task let go of the holder `released`, that it
    accepted `taken` as its holder, or that an Event records `claimed` as its claim, "" its release. With none of them, end
    the `stopped` row of the holder the task let go of."""

    name: ClassVar[str] = "mark_session"
    repeatable: ClassVar[bool] = True
    task: str
    nudged: float | None
    released: str | None = None
    taken: str | None = None
    claimed: str | None = None


class AddSpend(Write):
    """Add each of `steps`, a Model step or a compaction of a task at a time, to the Stay the task was in. `id` names the write, which the writer counts once
    however often it is sent. The answer is whether this send counted."""

    name: ClassVar[str] = "add_spend"
    repeatable: ClassVar[bool] = True
    id: str
    steps: list[dict[str, Any]]


class PutTaskLink(Write):
    """Store `ref` as a `role` link of the task with UUID `task`. The answer is `{written, requested_by, at}` of the
    link, or `{elsewhere: <task>}` for a pull request another task delivers; one sent again after the writer went before
    answering says it was written, which its caller treats as the first send's answer."""

    name: ClassVar[str] = "put_task_link"
    repeatable: ClassVar[bool] = True
    task: str
    role: str
    ref: str
    requested_by: str
    at: float

    def resent(self, answer: Any) -> Any:
        return {**answer, "written": True} if "written" in answer else answer


class PutAnsweredTaskLink(Write):
    """`link` and, when this write stores it, `answer`, the event that says so, in one transaction. The answer is
    `link`'s with `queued`: whether `answer` was queued, None when the link was not stored here and no event appended."""

    name: ClassVar[str] = "put_answered_task_link"
    repeatable: ClassVar[bool] = True
    link: PutTaskLink
    answer: AppendEvent

    def resent(self, answer: Any) -> Any:
        """A stored link with this write's own requester and time is the first send's, whose event it queued."""
        if "elsewhere" in answer:
            return answer
        stored = datetime.fromisoformat(answer["at"]).replace(tzinfo=UTC).timestamp()
        own = answer["requested_by"] == self.link.requested_by and abs(stored - self.link.at) < 0.001
        return {**self.link.resent(answer), "queued": True if own else answer["queued"]}


class RemoveTaskLink(Write):
    """Remove the `role` link of `ref` from the task with UUID `task`. The answer is `{removed, requested_by, at}`."""

    name: ClassVar[str] = "remove_task_link"
    repeatable: ClassVar[bool] = True
    task: str
    role: str
    ref: str


class CreateMilestone(Write):
    """Store a new milestone under the next key and, with `opened` (`fields`, `edge`), append its opened
    event in the same transaction, the writer naming the milestone in it. The answer is the key. Never sent again, as a
    second send would open a second milestone."""

    name: ClassVar[str] = "create_milestone"
    uuid: str
    title: str
    outcome: str
    description: str
    retro: str
    adrs: list[str]
    at: float
    by: str
    opened: dict[str, Any] | None


class UpdateMilestone(Write):
    """Set `changes` on the milestone `uuid` read at `version`; the answer is whether they are on its row. An archive is
    refused while the milestone holds an open task. It may be sent again: a row that holds it answers true."""

    name: ClassVar[str] = "update_milestone"
    repeatable: ClassVar[bool] = True
    uuid: str
    version: int
    changes: dict[str, Any]
    at: float
    by: str


class PutDocs(Write):
    """Write the doc index `rows`, each replacing the row of its path, and drop the row of `replacing`. With `filed`
    (`since`, the least id to match, and `besides`), a create of one row: the answer is `{held}` for the doc its owner
    already filed under the title, or `{taken}` when another doc holds its number. Else it is true. `archived` is the
    `machine:events` entry queued with rows that archive a doc, and `reason` why they do. With `single_spec`, an open
    specification of a milestone that has another one writes nothing and is answered `{spec}`."""

    name: ClassVar[str] = "put_docs"
    repeatable: ClassVar[bool] = True
    rows: list[dict[str, str | None]]
    replacing: str | None
    by: str
    filed: dict[str, Any] | None
    archived: dict[str, Any] | None
    single_spec: bool = False
    reason: str | None


class ActivateMachine(Write):
    """Make `document` (its states' ids apart, in `carried`) the active version of its machine over `base`, None for a
    create, moving the board's tasks as its `migrations` say. The answer is its hash: `digest`, or `alternate` when the
    store keeps another document under that."""

    name: ClassVar[str] = "activate_machine"
    document: dict[str, Any]
    carried: dict[str, str]
    digest: str
    alternate: str
    base: str | None
    activated: dict[str, Any]
    by: str


class RetireMachine(Write):
    """Drop the active version of `machine`, keeping every version."""

    name: ClassVar[str] = "retire_machine"
    machine: str
    by: str
    reason: str | None


class PutRunError(Write):
    """Keep `error` as why the run adapter instance cannot be read (`kind` `read`) or why its worker counts as down
    (`stopped`), or with None that it no longer does."""

    name: ClassVar[str] = "put_run_error"
    repeatable: ClassVar[bool] = True
    instance: str
    kind: Literal["read", "stopped"]
    error: str | None

    def apply(self, db: Connection) -> None:
        if self.error is None:
            held = (run_errors.c.instance == self.instance) & (run_errors.c.kind == self.kind)
            db.execute(delete(run_errors).where(held))
            return
        upsert = sqlite.insert(run_errors).values(instance=self.instance, kind=self.kind, error=self.error)
        db.execute(
            upsert.on_conflict_do_update(
                index_elements=[run_errors.c.instance, run_errors.c.kind], set_={"error": self.error}
            )
        )


class OpenRun(Write):
    """Keep the action of `key` waiting; the answer is its id, or None for one that ended, whose action is not taken again."""

    name: ClassVar[str] = "open_run"
    repeatable: ClassVar[bool] = True
    key: str
    task_id: str | None
    policy: str
    version: str
    rule: str
    kind: str
    depth: int

    def apply(self, db: Connection) -> str | None:
        return json.loads(_starpulse_board.open_run(db, self.model_dump_json()))


class CloseRuns(Write):
    """End each of the runs `ids` still waiting as `outcome`; the answer is the policy, rule and kind of each ended."""

    name: ClassVar[str] = "close_runs"
    ids: list[str]
    outcome: Literal[ActionOutcome.DONE, ActionOutcome.FAILED]
    reason: str | None

    def apply(self, db: Connection) -> list[dict[str, str]]:
        return json.loads(_starpulse_board.close_runs(db, self.model_dump_json()))


class DiscardRun(Write):
    """Delete the run `id` if it still waits, leaving no record of it."""

    name: ClassVar[str] = "discard_run"
    repeatable: ClassVar[bool] = True
    id: str

    def apply(self, db: Connection) -> None:
        _starpulse_board.discard_run(db, self.model_dump_json())


class KeepFailedRun(Write):
    """Keep a failure no policy's action made in actor history, already failed, which raises its task's moment."""

    name: ClassVar[str] = "keep_failed_run"
    repeatable: ClassVar[bool] = True
    key: str
    task: str
    kind: str
    reason: str

    def apply(self, db: Connection) -> None:
        _starpulse_board.keep_failed_run(db, self.model_dump_json())


class CheckResultRow(BaseModel):
    """A `check_results` row: `pull` names its pull request by (repository, number), None where none was bound."""

    id: str
    task_id: str
    pull: tuple[str, int] | None
    name: str
    verdict: CheckVerdict
    head_sha: str | None
    details: str | None


class KeepCheckResults(Write):
    """Write each of `rows` under its id, replacing what it said, and delete the `dropped` ones."""

    name: ClassVar[str] = "keep_check_results"
    repeatable: ClassVar[bool] = True
    rows: list[CheckResultRow]
    dropped: list[str]
    #: The policy actions behind a recorded result; None while the run has yet to report, which raises no moment.
    depth: int | None

    def apply(self, db: Connection) -> None:
        _starpulse_board.keep_check_results(db, self.model_dump_json())


class KeepWorkspace(Write):
    """Keep the workspace just made for a task; one not yet removed stays as it is, unless `replaces` is its folder."""

    name: ClassVar[str] = "keep_workspace"
    repeatable: ClassVar[bool] = True
    task_id: str
    kind: str
    folder: str
    replaces: str | None = None
    made_by: tuple[str, str] | None = None

    def apply(self, db: Connection) -> None:
        _starpulse_board.keep_workspace(db, self.model_dump_json())


class EndWorkspace(Write):
    """Stamp the removal of a task's workspace."""

    name: ClassVar[str] = "end_workspace"
    repeatable: ClassVar[bool] = True
    task_id: str

    def apply(self, db: Connection) -> None:
        _starpulse_board.end_workspace(db, self.model_dump_json())


class PutPolicy(Write):
    """Make `document` the version `digest` of the policy it names, unless its write rules do not load; the answer is the
    policy's id. Never sent again, as each send keeps a version."""

    name: ClassVar[str] = "put_policy"
    document: dict[str, Any]
    digest: str
    states: list[dict[str, str]]
    by: str


class WritePolicy(Write):
    """Judge the write `act` names of a policy over the store and make it, with `document` the policy to store; the answer
    is the policy's `name`, `id`, `version` and `overlaps`, or under `refused` why nothing was written. An edit or restore
    whose `act` names no `judged` version writes nothing, takes the fields the request gives and answers the `document`
    it would store and the `version` that is over. Never sent again, as each send that writes keeps a version."""

    name: ClassVar[str] = "write_policy"
    act: dict[str, str | None]
    document: dict[str, Any]
    report_overlaps: bool
    declared: dict[str, Any]
    by: str


class PutRoles(Write):
    """Make `items` the role list, unless a live state, an open task or a policy names a role it drops; the answer is the list's new
    version. Never sent again, as each send counts one."""

    name: ClassVar[str] = "put_roles"
    items: list[dict[str, str]]


class PutTaskKinds(Write):
    """Make `items`, each with its path, the kind list, unless an open task names a kind it drops; the answer is the
    list's new version. Never sent again, as each send counts one."""

    name: ClassVar[str] = "put_task_kinds"
    items: list[dict[str, Any]]


class PutTaskTypes(Write):
    """Make `items` the type list, unless an open task names a type it drops; the answer is the list's new version.
    Never sent again, as each send counts one."""

    name: ClassVar[str] = "put_task_types"
    items: list[dict[str, str]]


class _Finished(BaseModel):
    """A row of the spend norms, dated by the finish it counts."""

    model_config = ConfigDict(extra="forbid")

    kind: str
    size: int
    phase: str
    profile: str
    finished_on: float

    @field_serializer("finished_on", when_used="json")
    def _moment(self, finished_on: float) -> str:
        return _stored(finished_on)

    def row(self) -> dict[str, Any]:
        return self.model_dump() | {"finished_on": datetime.fromtimestamp(self.finished_on, UTC)}


class SpendWeight(_Finished):
    """A `spend_weights` row."""

    task_id: str
    wte: float
    steps: int
    built: str = ""


class SpendMedian(_Finished):
    """A `spend_norms` row."""

    median: float


class SpendRecord(BaseModel):
    """A `spend_records` row."""

    model_config = ConfigDict(extra="forbid")

    task_id: str
    finished_on: float
    kind: str
    size: int
    profile: str
    steps: int
    wte: float
    norm: float | None
    steps_median: float | None
    wte_per_step_median: float | None

    @field_serializer("finished_on", when_used="json")
    def _moment(self, finished_on: float) -> str:
        return _stored(finished_on)

    def row(self) -> dict[str, Any]:
        return self.model_dump() | {"finished_on": datetime.fromtimestamp(self.finished_on, UTC)}


class SpendRecordPhases(BaseModel):
    """A `spend_record_phases` row."""

    model_config = ConfigDict(extra="forbid")

    task_id: str
    phases: str

    def row(self) -> dict[str, Any]:
        return self.model_dump()


class SpendStepMedian(BaseModel):
    """A `spend_step_medians` row."""

    model_config = ConfigDict(extra="forbid")

    kind: str
    size: int
    profile: str
    steps: float | None
    wte_per_step: float | None

    def row(self) -> dict[str, Any]:
        return self.model_dump()


class KeepSpendNorm(Write):
    """Make `weights` the whole `spend_weights` rows of the tasks with the UUIDs `tasks`, `norms` the whole `spend_norms`
    rows of the (kind, size) `cells`, `records` the whole `spend_records` rows of the tasks `recorded`, `phases` the
    whole `spend_record_phases` rows of the tasks `phased`, and `medians` the whole `spend_step_medians` rows of the cells
    `stepped`."""

    name: ClassVar[str] = "keep_spend_norm"
    repeatable: ClassVar[bool] = True
    tasks: list[str]
    cells: list[tuple[str, int]]
    weights: list[SpendWeight]
    norms: list[SpendMedian]
    recorded: list[str] = []
    records: list[SpendRecord] = []
    phased: list[str] = []
    phases: list[SpendRecordPhases] = []
    stepped: list[tuple[str, int]] = []
    medians: list[SpendStepMedian] = []

    def apply(self, db: Connection) -> None:
        db.execute(delete(spend_weights).where(spend_weights.c.task_id.in_(self.tasks)))
        db.execute(delete(spend_records).where(spend_records.c.task_id.in_(self.recorded)))
        db.execute(delete(spend_record_phases).where(spend_record_phases.c.task_id.in_(self.phased)))
        for table, cells in ((spend_norms, self.cells), (spend_step_medians, self.stepped)):
            for kind, size in cells:
                db.execute(delete(table).where(table.c.kind == kind, table.c.size == size))
        written = (
            (spend_weights, self.weights),
            (spend_norms, self.norms),
            (spend_records, self.records),
            (spend_record_phases, self.phases),
            (spend_step_medians, self.medians),
        )
        for table, rows in written:
            if rows:
                db.execute(insert(table), [row.row() for row in rows])
