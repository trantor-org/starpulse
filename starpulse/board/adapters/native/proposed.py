"""What the board's rules say of a write no store holds: the task states and facts its caller supplies stand for the
store's, the write is drawn and judged as a real one is, and nothing is read from the History or written."""

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from starpulse.board.adapters.native.record import _front_of, _plain, _record_in, _Spelled
from starpulse.board.adapters.native.scan import _strings
from starpulse.board.adapters.native.writes import _checked, _drawer, _held_state, _Linker, _ruled
from starpulse.board.model.acceptance import proof_of
from starpulse.board.model.judge import Judge, made_edit
from starpulse.board.model.writes import Written

if TYPE_CHECKING:
    from starpulse.board.adapters.native.filing import Filing


@dataclass(frozen=True)
class Proposals:
    """The proposed writes of one board, judged by its `gate` over what each supplies."""

    gate: Judge
    spelled: _Spelled
    link: _Linker
    unstarted: frozenset[str]
    review: str | None
    filing: Filing

    def stated(self, state: Mapping[str, Any]) -> dict[str, Any]:
        """The record of the task `state` describes, its status spelled as the board spells it."""
        unfiled: dict[str, Any] = {"risks": None, "lensNotes": None}  # neither is in a task file
        record = _record_in({}, "") | unfiled | dict(state)
        if status := record.get("status"):
            record["status"] = self.spelled.get(self.spelled.key_of(status) or "", status)
        for field in ("acceptanceCriteria", "definitionOfDone"):
            record[field] = [{"n": n} | item | proof_of(item) for n, item in enumerate(record[field], 1)]
        return record

    def create(
        self,
        title: str,
        details: Mapping[str, Any],
        actor: str,
        others: Sequence[Mapping[str, Any]],
    ) -> Written:
        """What the rules say of `actor` creating the task, beside the tasks `others` states."""
        records = {record["id"]: record for record in others}
        return self.filing.judged(title, details, actor, self._supposed(records, (), {}))

    def edit(
        self,
        record: Mapping[str, Any],
        changes: Mapping[str, Any],
        comment: str,
        actor: str,
        others: Sequence[Mapping[str, Any]],
        pulls: Sequence[Mapping[str, Any]],
        trails: Mapping[str, Sequence[Mapping[str, Any]]],
        *,
        audit: bool,
    ) -> Written:
        """What the rules say of `actor` changing `record` by `changes`; an `audit` judges the task actor too."""
        from starpulse.event_log.writer.writes import EditTask  # noqa: PLC0415 -- loading a native board loads no pydantic

        task = record["id"]
        gate = self._supposed({each["id"]: each for each in [*others, record]}, pulls, trails)
        row = {
            "state_key": self.spelled.key_of(record["status"]),
            "state": record["status"],
            "assignee": record["assignee"],
            "holder": record["assignee"],
            "plan_revisions": 0,
            "criteria": [
                item | {"kind": kind}
                for kind, field in (("ac", "acceptanceCriteria"), ("dod", "definitionOfDone"))
                for item in record[field]
            ],
            "archived_on": None,
            "previous_key": None,
            "previous": None,
        }
        held_record = dict(record) | {"comments": list(record["comments"])}
        try:
            edit = _drawer(self.spelled, self.gate, self.link, self.unstarted, self.review)(
                task, changes, comment, actor
            )(row)
            write = EditTask(board=gate.config(), task=task, head=0, by="", depth="", profile_revision=0, **edit)

            def drawn() -> dict[str, Any]:
                return made_edit(write.model_dump_json(), held_record, _held_state(row))

            made = _checked(write, drawn) or drawn()
            judged = _ruled(gate, made, edit, audit)
        except ValueError as refusal:
            return Written(False, f"{task}: {refusal}")
        return judged if judged is not None else Written(True, task)

    def _supposed(
        self,
        records: Mapping[str, Mapping[str, Any]],
        pulls: Sequence[Mapping[str, Any]],
        trails: Mapping[str, Sequence[Mapping[str, Any]]],
    ) -> Judge:
        """The board's rules reading `records`, `pulls` and `trails` where they would read the store."""
        gate, key_of = self.gate, self.spelled.key_of
        ended = {gate.done, gate.final_lane}

        def sharing(field: str, value: str) -> list[str]:
            return [
                task
                for task, record in records.items()
                if not record.get("archived")
                and key_of(record["status"]) not in ended
                and value in _strings(_plain(_front_of(record)).get(field))
            ]

        def kind_of(task: str) -> str | None:
            wanted = task.lower()
            return next(
                (
                    str(kind)
                    for other, record in records.items()
                    if other.lower() == wanted
                    and not record.get("archived")
                    and key_of(record["status"]) not in ended
                    and (kind := _front_of(record).get("kind"))
                ),
                None,
            )

        def dependencies_of(ids: Collection[str]) -> dict[str, list[str]]:
            return {task: list(records[task]["dependencies"]) for task in ids if task in records}

        def pull_of(repo: str, number: int) -> Mapping[str, Any] | None:
            for pull in pulls:
                if (pull["repo"], pull["number"]) == (repo, number):
                    return {key: value for key, value in pull.items() if key not in ("role", "repo")}
            return None

        def linked(_uuid: str) -> list[tuple[str, str, int]]:
            return [(pull["role"], pull["repo"], pull["number"]) for pull in pulls]

        return replace(
            gate,
            kind_of=kind_of,
            state_of=lambda task: key_of(records[task]["status"]) if task in records else None,
            archived=lambda task: bool(records.get(task, {}).get("archived")),
            holders=sharing,
            dependencies_of=dependencies_of,
            pull_of=pull_of,
            result_of=None,  # a stated pull request carries its `results`
            linked=linked,
            trail_of=lambda machine, _task: trails.get(machine, ()),
        )
