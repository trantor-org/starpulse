"""Feed views: the snapshot, its deltas and subscribers."""

import logging
import queue
import time
from collections.abc import Callable, Collection, Mapping, Sequence
from concurrent.futures import Executor
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

from pydantic_core import from_json, to_json

from starpulse.board.model.entry import Cells, default_cell
from starpulse.board.model.feed.follow import _ledger_changes
from starpulse.board.model.feed.keep import local_midnight
from starpulse.board.model.feed.shared import (
    DELIVERS,
    FEED_EVENT_RESEND,
    LEDGER_WINDOW,
    LINKED,
)
from starpulse.board.model.ledger import MERGE_EVENT
from starpulse.board.model.view import skill_of
from starpulse.contracts.classification import ALLOWED, profile_of
from starpulse.contracts.operator_ask import pause_reason
from starpulse.contracts.tiers import derived_tier
from starpulse.event_log.readmodel.hot_sql import CARD_JSON, Shape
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
    "released": None,
    "archived": False,
    "labels": [],
    **dict.fromkeys(ALLOWED),
    "start_criteria": [],
    "ask": None,
    "created_at": 0.0,
    "entered_at": 0.0,
    "updated_at": 0.0,
    "description": "",
    "final_summary": "",
    "dependencies": [],
    "dependency_kinds": {},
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
#: What a Task's neighbours read of it: its lane, dependencies, pull requests, criteria, summary, freeze and references.
DEPENDENCY_READS = LEAN_READS - {"description"}
#: The reads `read_model_detail` draws from; a read naming none of them takes `_UNDETAILED` instead.
_DETAILED = frozenset({"description", "criteria", "links", "readable"})
_UNDETAILED = {"delivered": [], "definition_of_done": [], "pause_reason": ""}
#: The row columns a card copies as the row holds them: a read of these alone takes each row as its id, lane and them.
_VERBATIM = frozenset(
    {"title", "assignee", "released", "labels", "milestone", "type", "dependencies", "dependency_kinds", "actor_memory"}
)

#: Every card field `cards` draws: those SQL writes, and those only the feed holds.
CARD_FIELDS = CARD_JSON | {
    "model",
    "effort",
    "profile",
    "skill",
    "sessionActivity",
    "awaiting",
    "pauseReason",
    "waitingForRoom",
}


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


def summary_agent(
    summary: Mapping[str, Any],
    workable: bool = False,
    moves: Mapping[str, Any] = {},
    defaults: Mapping[str, Mapping[str, Mapping[str, str]]] = {},
) -> dict:
    """One read-model summary as an agent on the Board machine: what a card draws; its record is the task query's.

    `entered` is when the Task entered its lane, which a write that keeps the lane leaves, and a workable Task is workable
    since then: the read model keeps no finer date. `updated_at` is its last write of any kind. Its model and effort are
    its own fields; a Task with no model draws the board's `defaults` for its kind and size. `profile` is the one string
    the two make, for the readers that still parse it.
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
        "profile": profile_of(model, effort),
        "start_criteria": list(summary.get("start_criteria") or []),
        "ask": summary.get("ask") or None,
        "source": summary.get("source") or "",
        "follows": summary.get("follows") or "",
        "frozen": dict(summary["frozen"]) if summary.get("frozen") else None,
        "assignee": summary["assignee"],
        "previous": summary.get("previous_key"),
        "released": summary["released"],
        "labels": list(summary["labels"]),
        "milestone": summary["milestone"],
        "type": summary["type"],
        "dependencies": list(summary.get("dependencies", ())),
        **({"dependency_kinds": dict(marks)} if (marks := summary.get("dependency_kinds")) else {}),
        "references": list(summary.get("references", ())),
        "prs": [],
        "stored": {key: summary.get(key) for key in STORED},
        "runs": [],
        "description": "",
        "criteria": [],
        "pause_reason": None,
        "awaiting": awaited if isinstance(awaited := summary["actor_memory"].get("awaited"), dict) else None,
        "moves": dict(moves),
        "created": summary["created_at"],
        "entered": summary["entered_at"],
        "updated_at": summary["updated_at"],
        "workable": workable,
        "workable_since": summary["entered_at"] if workable else None,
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
    "profile",
    "labels",
    "milestone",
    "type",
    "follows",
    "created",
    "entered",
    "updated_at",
)


def done_dot(agent: dict) -> dict:
    """A Done task as the snapshot and its deltas carry it: what the Star Map and the counts draw, none of the record."""
    return {key: agent[key] for key in _DONE_DOT if key in agent}


def settled_entry(summary: Mapping[str, Any], defaults: Mapping[str, Mapping[str, Mapping[str, str]]] = {}) -> dict:
    """An archived Done task as the snapshot's `settled` carries it, from the columns `settled_done` reads: the read model
    keeps only when it last changed, so that is when it settled, and it has no creation date. Its model is `summary_agent`'s."""
    model, effort = assigned(summary, defaults)
    return {
        "state": summary["state"],
        "at": summary["updated_at"],
        "created": None,
        "title": summary["title"],
        "model": model or "",
        "effort": effort or "",
        "profile": profile_of(model, effort),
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
        "criteria": [{"text": item["text"], "checked": item["checked"]} for item in acceptance],
        "definition_of_done": [{"text": item["text"], "checked": item["checked"]} for item in done],
        "pause_reason": pause_reason(row.get("ask")) if waits_on_person else "",
    }


class ViewMethods:
    _read_model: ReadModel  # `BoardFeed` sets all five
    _clock: Callable[[], float]
    _drawn: Mapping[str, dict]
    _delivery_phase: str | None
    row_revision: int

    def archived_cards(
        self,
        ids: Collection[str] | None = None,
        since: float | None = None,
        milestone: str | None = None,
        limit: int | None = None,
        offset: int = 0,
        label: str | None = None,
    ) -> list[dict]:
        """The archived Tasks as cards, newest first: those `ids` names, changed at or after `since`, of `milestone` and
        carrying `label`, when given, and only the `limit` of them after the newest `offset`."""
        return [
            summary_agent(summary, defaults=self._default_profiles)
            for summary in self._read_model.archived(None, limit, milestone, ids, since, offset, label)
        ]

    def archived_count(self, milestone: str | None = None, label: str | None = None) -> int:
        """How many Tasks are archived, of `milestone` and carrying `label` when given."""
        return self._read_model.archived_count(milestone, label)

    def run_list(self) -> dict[str, Any]:
        """`GET /api/jobs` and `GET /api/jobs/{name}`: the snapshot's `dags`, `domains`, `cues`, `pools` and `error`, with no board read."""
        with self._lock:
            return {
                "dags": self._workflow_rows,
                **declared(self._domains, self._cues, self._processes),
                "pools": self._drawn_pools(),
                "error": self._error(),
            }

    def declared_jobs(self) -> dict[str, Any]:
        """The config's `domains` and `cues`, which a `jobs` frame carries beside the event's own fields."""
        with self._lock:
            return declared(self._domains, self._cues, self._processes)

    def contract_inputs(self) -> dict[str, Any]:
        """The `dags` and `cues` of the snapshot, the only two fields the doctor's contract checks read, with no board read."""
        with self._lock:
            return {"dags": self._workflow_rows, "cues": list(self._cues)}

    def tasks_of(self, ids: Collection[str]) -> dict[str, dict]:
        """The unarchived Tasks `ids` name, a Done one of any age too, by id in one read, with what a digest of a
        dependency reads (no verdicts or description); a Task named by an alias or not held is left out."""
        return {agent["id"]: agent for agent in self.listed(DEPENDENCY_READS, only=ids, since=0.0)} if ids else {}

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
            rows = self._read_model.listed(self._roles.done, since, columns, only=only)
            return [
                {key: value for key, value in row.items() if key not in ("state_key", "previous_key") or key in reads}
                | {"state": row["state_key"] or row["state"]}
                | ({"previous": row["previous_key"]} if "previous" in row else {})
                for row in rows
            ]
        summaries = [
            _UNREAD | summary
            for summary in self._read_model.listed(
                self._roles.done,
                since,
                columns,
                workable="workable" in reads,
                criteria="criteria" in reads,
                only=only,
            )
        ]
        pulls = self._pull_links(summaries) if "links" in reads else {}
        detailed = not _DETAILED.isdisjoint(reads)
        agents = [
            self._hot_agent(
                summary, summary.get("ready", False), pulls.get(summary["id"], ()), "readable" in reads, detailed
            )
            for summary in summaries
        ]
        return [self._active(agent) for agent in agents] if "active" in reads else agents

    def cards(
        self,
        shape: Shape,
        only: Collection[str] | None = None,
        listed: Mapping[str, Callable[[list[str]], Mapping[str, str]]] = MappingProxyType({}),
    ) -> tuple[str, int]:
        """The live Tasks' cards (with `only`, just those ids) of `shape` (`CARD_FIELDS`) as one JSON array, in id order, and how many: SQL writes
        each card's JSON, and the feed adds only the fields it alone holds, so no card is decoded, built or encoded.
        `listed` answers a field by its response key for all the ids at once: each id's JSON, written as it stands."""
        written = tuple(field for field in shape if field[1] in CARD_JSON)
        added = [field for field in shape if field[1] not in CARD_JSON]
        drawn = [field for field in added if field[0] not in listed]
        roles = self._roles
        attention = roles.attention or ""
        rows = self._read_model.cards(
            roles.done, self.done_since(), written, parts=bool(added), attention=attention, only=only
        )
        if not added:
            return "[" + ",".join(row.card for row in rows) + "]", len(rows)
        # each card's object less its `}`, then the added fields' object less its `{`
        joint, working = ("," if written else ""), roles.working
        ids = [row.id for row in rows]
        read = {f"{to_json(key).decode()}:": answer(ids) for key, answer in listed.items()}
        items = []
        for row in rows:
            held = row.lane == working and bool(row.assignee)
            fields = {key: _project(self._card_field(name, row, held), sub) for key, name, sub in drawn}
            members = [to_json(fields).decode()[1:-1], *(key + found[row.id] for key, found in read.items())]
            body = ",".join(filter(None, members))
            items.append(row.card[:-1] + (joint if body else "") + body + "}")
        return "[" + ",".join(items) + "]", len(rows)

    def _card_field(self, name: str, row: Any, held: bool) -> Any:
        """A card field `cards` leaves to the feed, as `summary_agent`, `_active` and the `Task` resolvers draw it;
        `held` says a session works the card's task."""
        if name in ("model", "effort", "profile"):
            model, effort = assigned(row._asdict(), self._default_profiles)
            return {"model": model, "effort": effort, "profile": profile_of(model, effort)}[name]
        if name == "skill":
            machine = self.machines.get(row.skill) if row.skill else None
            return None if machine is None else skill_of(row.substate, {"name": row.skill, "machine": machine})
        if name == "sessionActivity":
            return self._activity(row.assignee) if held else None
        if name == "pauseReason":
            return pause_reason(from_json(row.ask)) if row.ask else ""
        if name == "waitingForRoom":
            return True if row.resume_held or row.slot_wanted else None  # any lane: a held resume waits for room too
        awaited = from_json(row.awaited) if held and row.awaited else None
        return awaited if isinstance(awaited, dict) else None

    def _pull_links(self, rows: Sequence[Mapping[str, Any]]) -> dict[str, list[tuple[str, str]]]:
        """The `(role, page)` of each pull request each row's task has a `delivers` or `cites` link to, by task id: a task with no UUID has none."""
        named = {uuid: str(row["id"]) for row in rows if (uuid := row["uuid"]) and uuid != row["id"]}
        found: dict[str, list[tuple[str, str]]] = {}
        for uuid, links in self._read_model.linked(list(named), LINKED).items():
            if pages := [(role, url) for role, ref in links if (url := self._change_url(ref))]:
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
        detail = read_model_detail(summary, self._roles.attention, links) if detailed else _UNDETAILED
        agent = (
            summary_agent(summary, ready, self._read_model_moves(summary), self._default_profiles)
            | detail
            | {"final_summary": summary["final_summary"], "references": list(summary["references"])}
        )
        return agent | self._read_model_readable(summary) if readable else agent

    def _active(self, agent: dict) -> dict:
        """A copy of a held working task's agent with its holder's `session_activity`; any other task awaits nothing."""
        if agent["state"] != self._roles.working or not agent.get("assignee"):
            return {**agent, "awaiting": None} if agent.get("awaiting") else agent
        return {**agent, "session_activity": self._activity(agent["assignee"])}

    def drawn_task(self, task_id: str) -> tuple[dict | None, str | None]:
        """The agent a whole build draws on the board flow for the Task (a Done one as its dot), None when the Task is
        not live; and the milestone the build counts it in off the board, None when it counts in none."""
        done, since = self._roles.done, self.done_since()
        found = self._read_model.snapshot(done, since, task_id)
        if not found:
            return None, self._read_model.cold_done(done, since, task_id).get(task_id)
        ready = bool(self._read_model.ready(found[0]["state_key"], done, task_id))
        agent = self._active(self._hot_agent(found[0], ready, self._pull_links(found).get(task_id, ())))
        return (done_dot(agent) if agent["state"] == done else agent), None

    def cold_done(self) -> dict[str, str]:
        """The milestone of each Done Task the board flow leaves out and `milestone_done` counts, by id."""
        return self._read_model.cold_done(self._roles.done, self.done_since())

    def settled(self, only: str | None = None) -> dict[str, dict]:
        """The Done Tasks archived in the last day as `settled` entries by id; `only` limits them to one Task."""
        rows = self._read_model.settled_done(self._roles.done, self._clock() - LEDGER_WINDOW, only)
        return {row["id"]: settled_entry(row, self._default_profiles) for row in rows}

    def settled_ids(self) -> list[str]:
        """The ids `settled` names, without building their entries."""
        return self._read_model.settled_ids(self._roles.done, self._clock() - LEDGER_WINDOW)

    def archived_today_ids(self) -> set[str]:
        """The ids of the Tasks archived in the last day, whatever lane each left from."""
        return self._read_model.archived_ids(self._clock() - LEDGER_WINDOW)

    def milestone_counts(self) -> dict[str, int]:
        """How many Done Tasks off the board and not settled each milestone holds."""
        return self._read_model.milestone_done(self._roles.done, self.done_since())

    def archived_today(self) -> int:
        """How many Tasks were archived since local midnight."""
        return self._read_model.archived_since(local_midnight(self._clock()))

    def done_fields(self) -> dict[str, Any]:
        """The snapshot's account of Done Tasks off the board."""
        counts, archived = self.milestone_counts(), self.archived_today()
        return {"settled": self.settled(), "cold_done": [], "milestone_done": counts, "archived_today": archived}

    def _machine_lanes(
        self, now: float, machine: str | None = None, task: str | None = None, part: tuple[int, int] | None = None
    ) -> dict[str, list[Any]]:
        """The tasks of each drawn machine but the board, as the page draws them."""
        since = self.done_since(now)
        return self._read_model.machine_lanes(since, self._roles.done, since, machine, task, part)

    def machine_agents(
        self, only: str | None = None, task: str | None = None, part: tuple[int, int] | None = None
    ) -> list[tuple[str, Any]]:
        """Every task of a machine but the board (`only`: that machine's alone; `task`: that Task's alone) as the snapshot draws
        it, with its machine's name."""
        lanes = self._machine_lanes(self._clock(), only, task, part)
        return [(name, agent) for name in self._drawn if name != "board" for agent in lanes.get(name, [])]

    def machine_array(
        self, shape: Shape, only: str | None = None, trail: int | None = None, part: tuple[int, int] | None = None
    ) -> tuple[str, int]:
        """`machine_agents` as the JSON array a list of `shape` sends, each trail cut to its `trail` newest steps, and its
        length."""
        since = self.done_since(self._clock())
        arrays = self._read_model.machine_arrays(shape, trail, since, self._roles.done, since, only, part)
        found = [arrays[name] for name in self._drawn if name != "board" and name in arrays]
        return f"[{','.join(rows for rows, _ in found)}]", sum(count for _, count in found)

    def _flows(self, now: float) -> tuple[list[dict], dict[str, dict]]:
        """Every flow with its tasks as the page draws them, and each machine's derivation (`machine_ties.derive`)."""
        lanes = self._machine_lanes(now)
        flows = [
            {
                "name": "board",
                "machine": self._drawn["board"],
                "agents": [done_dot(a) if a.get("state") == self._roles.done else a for a in self.listed()],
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
        return flows, derive(flows, now)

    def build_ledgers_on(self, worker: Executor) -> None:
        """Rebuild the Ledger on `worker` from now on, so the thread that applied the update returns at once; updates that
        arrive while a build waits for the worker share the one build, which reads the latest."""
        self._ledger_worker = worker

    def _refresh_ledgers(self) -> None:
        """Rebuild the Ledger page requests read, and send it when it or its strip differs from the one last sent; the
        caller does not hold the lock.

        The build (a lane history read and the pairing) runs outside the lock, from the pulls and runs the lock hands
        it, so no page request waits on it. Builds run one at a time, each from what it reads as it starts, so the
        last to finish reflects the latest update. A feed that ties no workflow to an event has no Ledger to build.
        """
        if not self._ties:
            return
        if self._ledger_worker is None:
            self._build_ledgers()
        elif not self._ledger_queued.is_set():  # two racing callers may queue two builds, never none
            self._ledger_queued.set()
            self._ledger_worker.submit(self._build_queued)

    def _build_queued(self) -> None:
        self._ledger_queued.clear()  # before the build reads, so an update during it queues the next
        try:
            self._build_ledgers()
        except Exception:
            logger.warning("feed: the Ledger was not rebuilt", exc_info=True)

    def _build_ledgers(self) -> None:
        with self._building:
            with self._lock:
                pulls, recent, since = self._pulls, self._recent_runs(), self._clock() - LEDGER_WINDOW
            full = self._ledger(pulls, recent, since)
            with self._lock:
                self._ledger_full = full
                view = self._ledger_view(full)
                strip_ = view["mergeStrip"]
                changed = _ledger_changes(self._ledgers, view["ledgers"])
                marks = (strip_ and strip_["buckets"], view["mergePins"])
                shown = (self._strip and self._strip["buckets"], self._pins)
                self._ledgers, self._strip, self._pins = view["ledgers"], strip_, view["mergePins"]
                for event, changes in self._watchers:
                    if event in changed or (event == MERGE_EVENT and marks != shown):
                        changes.put({"rows": changed.get(event, []), **self._marks_of(event)})
                if marks != shown:
                    self._publish("ledgers", {"mergeStrip": strip_, "mergePins": view["mergePins"]})

    def _drawn_pools(self) -> list[dict]:
        """Every instance's concurrency pools, each named `<instance>/<pool>` like the `pool` a workflow names."""
        return [
            {**pool, "name": f"{instance}/{pool['name']}"} for instance, pools in self._pools.items() for pool in pools
        ]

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

    def ledger_marks(self) -> dict:
        """The snapshot's merge strip and pins as of the clock now."""
        with self._lock:
            return self._marks_now()

    def _marks_now(self) -> dict:
        # a feed that ties no workflow to an event has no Ledger, so it has no merge strip or pins to read
        if not self._ties:
            return {"mergeStrip": None, "mergePins": []}
        return self._ledger_marks(self._ledger_full)

    def _snapshot(self, now: float, modelled: dict[str, Any]) -> dict[str, Any]:
        """The snapshot from `modelled` and the state the feed holds; the caller holds the lock."""
        return {
            "graphs": [*self._drawn, "runs"],
            **modelled,
            "dags": self._workflow_rows,
            "pools": self._drawn_pools(),
            "pulls": self._pulls,
            **self._marks_now(),
            "roles": self._roles.wire(),
            "delivery_phase": self._delivery_phase,
            "error": self._error(),
            "reading": self._replaying(),
            **declared(self._domains, self._cues, self._processes),
            "now": now,
        }
