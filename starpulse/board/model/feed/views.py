"""Feed views: the snapshot, its deltas and subscribers."""

import logging
import queue
import time
from collections.abc import Callable, Collection, Mapping, Sequence
from datetime import datetime
from typing import TYPE_CHECKING, Any

from pydantic_core import from_json

from starpulse.board.model.acceptance import proof_of
from starpulse.board.model.cells import Cells, default_cell
from starpulse.board.model.feed.shared import (
    DELIVERS,
    FEED_EVENT_RESEND,
    LINKED,
    SETTLED_WINDOW,
)
from starpulse.board.model.view import skill_of
from starpulse.contracts.classification import ALLOWED
from starpulse.contracts.operator_ask import pause_reason, pending
from starpulse.contracts.pull_urls import link_url
from starpulse.contracts.tiers import derived_tier
from starpulse.event_log.readmodel.hot_sql import Shape
from starpulse.machine_engine.model.machine_ties import derive

if TYPE_CHECKING:  # annotation only: the event log opens the database stack
    from starpulse.event_log.readmodel.read_model import ReadModel

logger = logging.getLogger(__name__)

#: What a row column `BoardFeed.listed` leaves unread reads as on a card.
_UNREAD: dict[str, Any] = {
    "id": "",
    "seq": 0,
    "version": 0,
    "title": "",
    "type": "",
    "state": "",
    "state_key": None,
    "previous_key": None,
    "priority": None,
    "milestone": "",
    "assignee": None,
    "previous": "",
    "archived": False,
    "labels": [],
    **dict.fromkeys(ALLOWED),
    "start_criteria": [],
    "ask": None,
    "stuck": None,
    "created_on": 0.0,
    "entered_on": 0.0,
    "updated_on": 0.0,
    "description": "",
    "final_summary": "",
    "dependencies": [],
    "dependency_kinds": {},
    "dependency_needs": [],
    "references": [],
    **dict.fromkeys(("impact", "urgency", "source", "follows", "frozen")),
    "tier": None,
    "uuid": "",
    "aliases": [],
    "actor_memory": {},
    "phase": None,
    "substate": None,
    "skill": None,
    "criteria": [],
}
#: Every row column and derived part a card can be drawn from: what `BoardFeed.listed` reads unless told less.
CARD_READS = frozenset({*_UNREAD, "workable", "readable", "links", "active"})
#: What a `lean` read of a Task holds: the card without its derived verdicts.
LEAN_READS = CARD_READS - {"workable", "readable", "active"}
#: The reads `read_model_detail` draws from; a read naming none of them takes `_UNDETAILED` instead.
_DETAILED = frozenset({"description", "criteria", "links", "readable"})
_UNDETAILED = {"delivered": [], "definition_of_done": [], "pause_reason": ""}
#: The row columns a card copies as the row holds them: a read of these alone takes each row as its id, lane and them.
_VERBATIM = frozenset(
    {
        "title",
        "assignee",
        "labels",
        "milestone",
        "type",
        "dependencies",
        "dependency_kinds",
        "dependency_needs",
        "actor_memory",
    }
)


def _project(value: Any, shape: Shape | None) -> Any:
    """`value` as a selection of `shape` reads it: each object holding only its selected fields, under their keys."""
    if shape is None or value is None:
        return value
    if isinstance(value, list):
        return [_project(one, shape) for one in value]
    return {key: _project(value.get(name), sub) for key, name, sub in shape}


def declared(
    domains: Mapping[str, Sequence[str]] | None = None,
    cues: Sequence[dict] = (),
    processes: Mapping[str, Sequence[tuple[str, Sequence[str]]]] | None = None,
) -> dict:
    """The workflow relationships the page draws: the board adapter's cues, and the config's domains.

    `domains` names workflows as `<instance>/<workflow>`, and so does each cue's `dag`.
    """
    procs = processes or {}

    def dags_of(names: Sequence[str]) -> list[dict]:
        return [{"name": dag} for dag in names]

    return {
        "cues": list(cues),
        "domains": [
            {
                "name": name,
                "dags": dags_of(dags),
                "processes": [{"name": pname, "dags": dags_of(p_dags)} for pname, p_dags in procs.get(name, ())],
            }
            for name, dags in (domains or {}).items()
        ],
    }


#: The card fields the read model stores on a task's row (`card_fields`), which an agent carries under `stored`; one a
#: read left out is None.
STORED = ("phase", "substate", "skill", "prs")


def assigned(task: Mapping[str, Any], defaults: Cells) -> tuple[str | None, str | None]:
    """The `(model, effort)` the task runs on: its own when it names a model, else its kind and size's cell of `defaults`."""
    if task.get("model") or not defaults:
        return task.get("model"), task.get("effort")
    cell = default_cell(task, defaults)
    return cell.get("model"), cell.get("effort")


def _seconds(at: datetime | float) -> float:
    """A time of a read-model row as the epoch seconds the feed's cards hold it as: a summary read has them already."""
    return at.timestamp() if isinstance(at, datetime) else at


def summary_agent(
    summary: Mapping[str, Any],
    workable: bool = False,
    moves: Mapping[str, Any] = {},
    defaults: Mapping[str, Mapping[str, Mapping[str, str]]] = {},
) -> dict:
    """One read-model summary as an agent on the Board machine: what a card draws; its record is the task query's.

    `entered` is when the Task entered its lane, which a write that keeps the lane leaves, and a workable Task is workable
    since then: the read model keeps no finer date. `updated_at` is its last write of any kind. Its model and effort are
    its own fields; a Task with no model draws the board's `defaults` for its kind and size.
    """
    model, effort = assigned(summary, defaults)
    return {
        "id": summary["id"],
        "uuid": "" if summary["uuid"] == summary["id"] else summary["uuid"],
        "aliases": list(summary["aliases"]),
        "title": summary["title"],
        "state": summary.get("state_key") or summary["state"],
        "impact": summary.get("impact") or "",
        "urgency": summary.get("urgency") or "",
        "tier": derived_tier(summary.get("tier"), summary.get("type") or "", summary.get("kind")),
        **{field: summary[field] for field in ALLOWED if summary.get(field) is not None},
        "model": model or "",
        "effort": effort or "",
        "start_criteria": list(summary.get("start_criteria") or []),
        "ask": pending(summary.get("ask"), summary.get("stuck")),
        "stuck": summary.get("stuck") or None,
        "source": summary.get("source") or "",
        "follows": summary.get("follows") or "",
        "frozen": dict(summary["frozen"]) if summary.get("frozen") else None,
        "assignee": summary["assignee"],
        "previous": summary.get("previous_key"),
        "labels": list(summary["labels"]),
        "milestone": summary["milestone"],
        "type": summary["type"],
        "dependencies": list(summary.get("dependencies", ())),
        **({"dependency_kinds": dict(marks)} if (marks := summary.get("dependency_kinds")) else {}),
        **({"dependency_needs": list(needs)} if (needs := summary.get("dependency_needs")) else {}),
        "references": list(summary.get("references", ())),
        "prs": [],
        "stored": {key: summary.get(key) for key in STORED},
        "runs": [],
        "description": summary.get("description") or "",
        "criteria": [],
        "pause_reason": None,
        "awaiting": awaited if isinstance(awaited := summary["actor_memory"].get("awaited"), dict) else None,
        "blocked_reason": summary["actor_memory"].get("refused"),
        "moves": dict(moves),
        "created": _seconds(summary["created_on"]),
        "entered": _seconds(summary["entered_on"]),
        "updated_at": _seconds(summary["updated_on"]),
        "workable": workable,
        "workable_since": _seconds(summary["entered_on"]) if workable else None,
        **({"reply_owed": owed} if (owed := summary["actor_memory"].get("reply_owed")) else {}),
        **({"slot_wanted": True} if summary["actor_memory"].get("slot_wanted") else {}),
        **(
            {"resume_held": True} if summary["actor_memory"].get("resume_held") else {}
        ),  # absent keeps an idle snapshot slim
    }


_DONE_DOT = (
    "id",
    "title",
    "state",
    "model",
    "effort",
    "labels",
    "milestone",
    "type",
    "follows",
    "created",
    "entered",
    "updated_at",
)


def done_dot(task: dict) -> dict:
    """A Done task as the snapshot and its deltas carry it: what the Star Map and the counts draw, none of the record."""
    return {key: task[key] for key in _DONE_DOT if key in task}


def settled_entry(summary: Mapping[str, Any], defaults: Mapping[str, Mapping[str, Mapping[str, str]]] = {}) -> dict:
    """An archived Done task as the snapshot's `settled` carries it, from the columns `settled_done` reads: the read model
    keeps only when it last changed, so that is when it settled, and it has no creation date. Its model is `summary_agent`'s."""
    model, effort = assigned(summary, defaults)
    return {
        "state": summary["state"],
        "at": summary["updated_on"],
        "created": None,
        "title": summary["title"],
        "model": model or "",
        "effort": effort or "",
        "milestone": summary["milestone"],
        "labels": list(summary["labels"]),
    }


def read_model_detail(
    row: Mapping[str, Any], attention: str | None = None, links: Sequence[tuple[str, str]] = ()
) -> dict:
    """The fields a summary leaves out that a Task's record draws: its pull requests (`prs`, the pages of its links), description, criteria,
    Definition of Done items and, in the `attention` lane, the first line of its stored ask."""
    acceptance = [item for item in row["criteria"] if item["kind"] == "ac"]
    done = [item for item in row["criteria"] if item["kind"] == "dod"]
    waits_on_person = attention is not None and row["state_key"] == attention
    return {
        "prs": list(dict.fromkeys(url for _, url in links)),
        "delivered": list(dict.fromkeys(url for role, url in links if role in DELIVERS)),
        "description": row["description"],
        "criteria": [{key: item[key] for key in ("n", "text", "checked")} | proof_of(item) for item in acceptance],
        "definition_of_done": [{key: item[key] for key in ("n", "text", "checked")} for item in done],
        "pause_reason": pause_reason(pending(row.get("ask"), row.get("stuck"))) if waits_on_person else "",
    }


class ViewMethods:
    _read_model: ReadModel  # `BoardFeed` sets all five
    _clock: Callable[[], float]
    _drawn: Mapping[str, dict]
    _delivery_phase: str | None
    row_revision: int

    if TYPE_CHECKING:  # `ReadMethods` defines it

        def continuation(self, task_id: str) -> str: ...

        def day_start(self, at: float) -> float: ...

    def archived_count(self, milestone: str | None = None, label: str | None = None) -> int:
        """How many Tasks are archived, of `milestone` and carrying `label` when given."""
        return self._read_model.archived_count(milestone, label)

    def jobs_beside(self) -> dict[str, Any]:
        """What the Jobs view draws beside the workflows of the Run read model: the `domains`, `cues`, `pools` and `error`, with no board read.
        No adapter reports a pool now, so `pools` is empty."""
        with self._lock:
            return {**declared(self._domains, self._cues, self._processes), "pools": [], "error": self._error()}

    def actor_memories(self) -> dict[str, dict]:
        """The memory the task actor keeps on each open Task, by id, in one read."""
        return {row["id"]: row["actor_memory"] for row in self.listed({"actor_memory"})}

    def listed(
        self, reads: Collection[str] = CARD_READS, *, only: Collection[str] | None = None, since: float | None = None
    ) -> list[dict]:
        """The live Tasks as the page's cards, queried on each call and drawn from only what `reads` names of
        `CARD_READS`: the row columns, and the derived `workable`, `criteria`, `readable` verdicts, pull request `links`
        and `active` session; what it leaves out reads as empty. `readable` reads the whole row, as the rules may. A read
        of `_VERBATIM` columns alone is each row's id, lane and those columns, with no card built. With `only`, just those ids;
        with `since`, a Done Task counts when changed at or after it, not after the longest keep."""
        since = self.done_since() if since is None else since
        columns = (
            set(_UNREAD)
            if "readable" in reads
            else {
                "id",
                "state",
                "state_key",
                *reads,
                *(["uuid"] if "links" in reads else []),
                *(["previous_key"] if "previous" in reads else []),
            }
        )
        if _VERBATIM.issuperset(reads):
            rows = self._read_model.listed(self._roles.resting_end, since, columns, only=only)
            return [
                {key: value for key, value in row.items() if key not in ("state_key", "previous_key") or key in reads}
                | {"state": row["state_key"] or row["state"]}
                | ({"previous": row["previous_key"]} if "previous" in row else {})
                for row in rows
            ]
        summaries = [
            _UNREAD | summary
            for summary in self._read_model.listed(
                self._roles.resting_end,
                since,
                columns,
                workable="workable" in reads,
                criteria="criteria" in reads,
                only=only,
            )
        ]
        pulls = self._pull_links(summaries) if "links" in reads else {}
        detailed = not _DETAILED.isdisjoint(reads)
        tasks = [
            self._hot_agent(
                summary, summary.get("ready", False), pulls.get(summary["id"], ()), "readable" in reads, detailed
            )
            for summary in summaries
        ]
        return [self._active(task) for task in tasks] if "active" in reads else tasks

    def _card_field(self, name: str, row: Any, held: bool) -> Any:
        """A card field SQL leaves to the feed, as `summary_agent`, `_active` and the `Task` resolvers draw it;
        `held` says a session works the card's task."""
        if name == "skill":
            machine = self.machines.get(row.skill) if row.skill else None
            return None if machine is None else skill_of(row.substate, {"name": row.skill, "machine": machine})
        if name == "sessionActivity":
            return self._activity(row.assignee, self.continuation(row.id)) if held else None
        if name == "pauseReason":
            return pause_reason(from_json(row.ask)) if row.ask else ""
        if name == "waitingForRoom":
            return True if row.resume_held or row.slot_wanted else None  # any lane: a held resume waits for room too
        if name == "blockedReason":
            return from_json(row.refused) if row.lane and row.refused else None  # an archived task moves nowhere
        awaited = from_json(row.awaited) if held and row.awaited else None
        return awaited if isinstance(awaited, dict) else None

    def _pull_links(self, rows: Sequence[Mapping[str, Any]]) -> dict[str, list[tuple[str, str]]]:
        """The `(role, page)` of each pull request each row's task has a `delivers` or `cites` link to, by task id: a task with no UUID has none."""
        named = {uuid: str(row["id"]) for row in rows if (uuid := row["uuid"]) and uuid != row["id"]}
        found: dict[str, list[tuple[str, str]]] = {}
        for uuid, links in self._read_model.linked(list(named), LINKED).items():
            if pages := [(role, url) for role, ref in links if (url := link_url(self.changes, ref))]:
                found[named[uuid]] = pages
        return found

    def _hot_agent(
        self,
        summary: dict,
        ready: bool,
        links: Sequence[tuple[str, str]] = (),
        readable: bool = True,
        detailed: bool = True,
    ) -> dict:
        detail = read_model_detail(summary, self._roles.meant("attention"), links) if detailed else _UNDETAILED
        task = (
            summary_agent(summary, ready, self._read_model_moves(summary), self._default_profiles)
            | detail
            | {"final_summary": summary["final_summary"], "references": list(summary["references"])}
        )
        return task | self._read_model_readable(summary) if readable else task

    def _active(self, task: dict) -> dict:
        """A copy of a held working task with its holder's `session_activity`; any other task awaits nothing."""
        if task["state"] != self._roles.meant("working") or not task.get("assignee"):
            return {**task, "awaiting": None} if task.get("awaiting") else task
        return {**task, "session_activity": self._activity(task["assignee"], self.continuation(task["id"]))}

    def drawn_task(self, task_id: str) -> tuple[dict | None, str | None]:
        """The task a whole build draws on the board flow for the Task (a Done one as its dot), None when the Task is
        not live; and the milestone the build counts it in off the board, None when it counts in none."""
        done, since = self._roles.resting_end, self.done_since()
        found = self._read_model.snapshot(done, since, task_id)
        if not found:
            return None, self._read_model.cold_done(done, since, task_id).get(task_id)
        ready = bool(self._read_model.ready(found[0]["state_key"], task_id))
        task = self._active(self._hot_agent(found[0], ready, self._pull_links(found).get(task_id, ())))
        return (done_dot(task) if task["state"] == done else task), None

    def cold_done(self) -> dict[str, str]:
        """The milestone of each Done Task the board flow leaves out and `milestone_done` counts, by id."""
        return self._read_model.cold_done(self._roles.resting_end, self.done_since())

    def settled(self, only: str | None = None) -> dict[str, dict]:
        """The Done Tasks archived in the last day as `settled` entries by id; `only` limits them to one Task."""
        rows = self._read_model.settled_done(self._roles.resting_end, self._clock() - SETTLED_WINDOW, only)
        return {row["id"]: settled_entry(row, self._default_profiles) for row in rows}

    def settled_ids(self) -> list[str]:
        """The ids `settled` names, without building their entries."""
        return self._read_model.settled_ids(self._roles.resting_end, self._clock() - SETTLED_WINDOW)

    def archived_today_ids(self) -> set[str]:
        """The ids of the Tasks archived in the last day, whatever lane each left from."""
        return self._read_model.archived_ids(self._clock() - SETTLED_WINDOW)

    def milestone_counts(self) -> dict[str, int]:
        """How many Done Tasks off the board and not settled each milestone holds."""
        return self._read_model.milestone_done(self._roles.resting_end, self.done_since())

    def archived_today(self) -> int:
        """How many Tasks of the Archived lane were archived since the board's midnight."""
        return self._read_model.archived_since(self.day_start(self._clock()))

    def done_fields(self) -> dict[str, Any]:
        """The snapshot's account of Done Tasks off the board."""
        counts, archived = self.milestone_counts(), self.archived_today()
        return {"settled": self.settled(), "cold_done": [], "milestone_done": counts, "archived_today": archived}

    def _machine_lanes(self, now: float, machine: str | None = None, task: str | None = None) -> dict[str, list[Any]]:
        """The tasks of each drawn machine but the board, as the page draws them."""
        since = self.done_since(now)
        return self._read_model.machine_lanes(since, self._roles.resting_end, since, machine, task)

    def machine_agents(self, only: str | None = None, task: str | None = None) -> list[tuple[str, Any]]:
        """Every task of a machine but the board (`only`: that machine's alone; `task`: that Task's alone) as the snapshot draws
        it, with its machine's name."""
        lanes = self._machine_lanes(self._clock(), only, task)
        return [(name, row) for name in self._drawn if name != "board" for row in lanes.get(name, [])]

    def machine_array(
        self, shape: Shape, only: str | None = None, *, task: str | None = None, open_only: bool = False
    ) -> tuple[str, int]:
        """`machine_agents` as the JSON array a list of `shape` sends, and its length. `task` keeps that task's rows
        alone, every one it has; `open_only` the rows of the open Tasks alone."""
        done = self._roles.resting_end
        if open_only:
            arrays = self._read_model.machine_arrays(shape, machine=only, open_outside=done)
        elif task is not None:
            arrays = self._read_model.machine_arrays(shape, machine=only, task=task)
        else:
            since = self.done_since()
            arrays = self._read_model.machine_arrays(shape, since, done, since, only)
        found = [arrays[name] for name in self._drawn if name != "board" and name in arrays]
        return f"[{','.join(rows for rows, _ in found)}]", sum(count for _, count in found)

    def _flows(self, now: float) -> tuple[list[dict], dict[str, dict]]:
        """Every flow with its tasks as the page draws them, and each machine's derivation (`machine_ties.derive`)."""
        lanes = self._machine_lanes(now)
        flows = [
            {
                "name": "board",
                "machine": self._drawn["board"],
                "agents": [done_dot(a) if a.get("state") == self._roles.resting_end else a for a in self.listed()],
            },
            *(
                {
                    "name": name,
                    "machine": self._drawn[name],
                    "agents": lanes.get(name, []),
                }
                for name in self._drawn
                if name != "board"
            ),
        ]
        return flows, derive(flows)

    def _replaying(self) -> bool:
        return self._awaiting and not self.ready.is_set()

    def _error(self) -> str | None:
        if self._replaying():
            return f"board: reading {self._source}"
        return "; ".join(f"{instance}: {error}" for instance, error in self._runs_errors.items()) or None

    def publish(self, kind: str, data: dict) -> None:
        """Put `kind`/`data` on every subscriber, as an adapter's own `_publish` does."""
        self._publish(kind, data)

    def _publish(self, kind: str, data: dict) -> None:
        with self._lock:
            self.revised.set()
            if kind in ("task", "move"):
                self.row_revision += 1
            if self._replaying() and not FEED_EVENT_RESEND.get(kind, False):
                return  # a replayed delta is history: the snapshot once the stream is read carries its result
            if kind == "task":
                self._sent_activity(data)
            for subscriber in self._subscribers:
                subscriber.put((kind, data))

    def _sent_activity(self, data: dict) -> None:
        state = ((data.get("agent") or {}).get("session_activity") or {}).get("state")
        if state is None:
            self._turned.pop(data["id"], None)
        else:
            self._turned[data["id"]] = state

    def subscribe(self) -> tuple[dict[str, Any], queue.Queue]:
        """The snapshot now and the queue of every change after it."""
        with self._lock:
            return self.snapshot(), self.follow_changes()

    def follow_changes(self) -> queue.Queue:
        """The queue of every change from now on, with no snapshot built: for a follower that discards it."""
        with self._lock:
            subscriber: queue.Queue = queue.Queue()
            self._subscribers.append(subscriber)
            return subscriber

    def unsubscribe(self, subscriber: queue.Queue) -> None:
        with self._lock:
            self._subscribers.remove(subscriber)

    def snapshot(self) -> dict[str, Any]:
        """What the page draws: every machine with its tasks, the workflow declarations, the workflows and their pools.
        The tasks are read before the lock is taken, because the feed holds none of them: a build holding the feed lock for
        its queries would keep a publish, and the comment it announces, off the stream for as long as the build ran."""
        now = time.time()
        modelled = self._modelled_fields(now)
        with self._lock:
            return self._snapshot(now, modelled)

    def _modelled_fields(self, now: float) -> dict[str, Any]:
        """The snapshot's fields read from a store: the flows and the Done account."""
        flows, derived = self._flows(now)
        return {
            "flows": [{**f, **derived.get(f["name"], {})} for f in flows],
            **self.done_fields(),
        }

    def _snapshot(self, now: float, modelled: dict[str, Any]) -> dict[str, Any]:
        """The snapshot from `modelled` and the state the feed holds; the caller holds the lock."""
        return {
            "graphs": [*self._drawn, "runs"],
            **modelled,
            "pulls": self._pulls,
            "roles": self._roles.wire(),
            "delivery_phase": self._delivery_phase,
            "error": self._error(),
            "reading": self._replaying(),
            **declared(self._domains, self._cues, self._processes),
            "now": now,
        }
