"""Opening incidents: the actor records each on its owner task, parks its finder there and publishes it. While a `global`
one is open it also records the owner as a blocker of each Waiting task, beside the tasks, event or milestone it already
waits on."""

import json
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from starpulse.actor.adapters.inbound.shared import logger
from starpulse.actor.model import derivation, incident_park
from starpulse.event_log.asks import incident_requests
from starpulse.event_log.tasks.incident_scope import (
    GLOBAL,
    INCIDENT_LABEL,
    dependency_closure,
    holds,
    incident_name,
    incident_source,
    topic_of,
)
from starpulse.event_log.tasks.incident_scope import finders as finders_of

if TYPE_CHECKING:  # annotation only
    from starpulse.actor.adapters.inbound.task_actor import TaskActor


class IncidentMixin:
    def _init_incident(
        self,
        cite: Callable[[str, str, Sequence[str]], None],
        publish: Callable[[str, bytes], None] | None,
        create: Callable[[str, str, str], str | None] | None,
    ) -> None:
        #: Files the owner task of an incident from its title, source and the report of its finder, and answers its id; None files none.
        self._create = create
        #: The owner this actor filed for each incident source, until the feed reports it: a second open in that gap joins it.
        self._made: dict[str, str] = {}
        #: Sends an incident's subject and body to NATS (`[bridge]` on); None publishes none.
        self._publish = publish
        #: Stores each ref a task lacks as a `cites` link of it, given the task's name and UUID.
        self._cite = cite

    def _record_parked(self: TaskActor, owner: str, names: Iterable[str]) -> None:
        # under the lock: a memory write replaces the task's whole record
        if incident := self._memory.of(owner).get(INCIDENT_LABEL):
            self._memory.keep(owner, **{INCIDENT_LABEL: incident_park.with_parked(incident, list(names))})

    def incidents_requested(self: TaskActor) -> None:
        """Make each incident open an agent asked for, then take the request back: the actor records the incident on its
        owner task, parks its finder's task on that owner, and publishes it. A second open of an incident an open owner
        already records joins that owner, parking only the joining finder's task."""
        if self._state is None:
            return
        for subject, row in incident_requests.requested(self._state).items():
            if self._open_incident(subject, row):  # a locked board keeps the request, which its own retry makes again
                incident_requests.withdraw(self._state, subject, row["at"])

    def covering(self: TaskActor, name: str) -> list[str]:
        """The owner of each open `global` incident, which holds `name` from starting whatever its lane: none holds its own
        owner or a task an owner depends on, directly or through another dependency, an incident of any other topic holds
        none, and an owner's Done closes its incident."""
        agent = self._feed.task(name, lean=True)
        if agent is None:
            return []
        return [
            owner["id"]
            for owner, scope in self._open_incidents()
            if holds(owner, scope, agent, self._dependency_closure(owner["id"]))
        ]

    def _dependency_closure(self: TaskActor, owner: str) -> set[str]:
        return dependency_closure(owner, lambda name: (self._feed.task(name, lean=True) or {}).get("dependencies", ()))

    def _open_incidents(self: TaskActor) -> Iterator[tuple[dict[str, Any], dict[str, Any]]]:
        """Each open task recording an incident, with the incident's record."""
        for owner in self._feed.open_tasks({"labels"}):
            if scope := self._incident_scope(owner):
                yield owner, scope

    def _incident_scope(self: TaskActor, owner: Mapping[str, Any] | None) -> dict[str, Any] | None:
        # the record of the incident the open task `owner` records, until it is Done
        if owner is None or INCIDENT_LABEL not in owner.get("labels", ()) or owner["state"] == self._feed.roles.done:
            return None
        return self._memory.of(owner["id"]).get(INCIDENT_LABEL)

    def _incident_owner(self: TaskActor, source: str, row: Mapping[str, Any]) -> tuple[str | None, bool]:
        """The open task the incident `source` waits on, and whether this call filed it: the owner an open incident
        records, else the `--owner` task the request names, else the one this actor filed that the feed has not yet
        reported, else a new one."""
        done = self._feed.roles.done
        if recorded := next((each["id"] for each, kept in self._open_incidents() if kept["source"] == source), None):
            self._made.pop(source, None)
            return recorded, False
        if given := row.get("owner"):
            agent = self._feed.task(given, lean=True)
            return (given if agent is not None and agent["state"] != done else None), False
        made = self._made.get(source)
        if made and (kept := self._read(made)) is not None and self._feed.roles.keyed(kept.get("status")) != done:
            return made, False
        failure = row.get("failures", {}).get(row["finder"])
        said = incident_park.report(row["finder"], self._tasks_of(row["finder"], ""), failure) if failure else ""
        if self._create is not None and (owner := self._create(f"Incident {row['type']} {row['key']}", source, said)):
            self._made[source] = owner
            return owner, True
        return None, False

    def _tasks_of(self: TaskActor, finder: str, owner: str) -> list[str]:
        # the tasks `finder`'s session holds that an open parks on the owner
        lanes = (self._feed.roles.ready, self._feed.roles.waiting, self._feed.roles.working, self._feed.roles.attention)
        return [
            agent["id"]
            for agent in self._feed.open_tasks()
            if agent["id"] != owner
            and agent["state"] in lanes
            and (holder := self._holder(agent["id"]))
            and holder == finder
        ]

    def _report_failures(
        self: TaskActor, owner: str, row: Mapping[str, Any], told: list[str], filed: bool
    ) -> tuple[list[str], bool]:
        """Comment on `owner` the failure of each finder of `row` it was not told of; the finders told, and whether a
        locked board left one untold. A filed owner's description holds its first finder's."""
        failures = row.get("failures", {})
        told = [*told, *([row["finder"]] if filed and row["finder"] in failures else [])]
        locked = False
        for finder in (each for each in finders_of(row) if each in failures and each not in told):
            comment = incident_park.report(finder, self._tasks_of(finder, owner), failures[finder])
            written = self._apply(owner, {}, comment, again=self.incidents_requested)
            locked = locked or written.transient
            if not written.transient:
                told.append(finder)
            if not (written.ok or written.transient):
                logger.warning("task actor: the failure of %s was not written on %s: %s", finder, owner, written.output)
        return told, locked

    def _open_incident(self: TaskActor, subject: str, row: Mapping[str, Any]) -> bool:
        """Make the open `row` asks for; False while a locked board left a task unparked, so the request must stay."""
        source = incident_source(subject)
        failing = bool(row.get("failingPull"))
        with self._lock:
            owner, filed = self._incident_owner(source, row)
            if owner is None:
                logger.warning("task actor: the incident %s has no open owner task and none was filed", source)
                return True
            agent = self._feed.task(owner, lean=True) or {
                "labels": [INCIDENT_LABEL]
            }  # a filed owner is not in the feed yet
            scope: dict[str, Any] = {
                "source": source,
                "finder": row["finder"],
                "at": row["at"],
                **({"failingPull": True} if failing else {}),
            }
            recorded = self._memory.of(owner).get(INCIDENT_LABEL)
            if (
                recorded and recorded["source"] != source
            ):  # one owner holds one incident: another's record must not stand for it
                logger.warning(
                    "task actor: the incident %s names %s, which already records %s, so it was not opened",
                    source,
                    owner,
                    recorded["source"],
                )
                return True
            kept = recorded or scope
            # a session that joins works the fault too; `finders_of` reads a row asked before rows listed `finders`
            if joined := [each for each in finders_of(row) if each not in finders_of(kept)]:
                kept = {**kept, "finders": [*finders_of(kept), *joined]}
            told, untold = self._report_failures(owner, row, list(kept.get("reported", ())), filed)
            if told:
                kept = {**kept, "reported": told}
            self._memory.keep(owner, **{INCIDENT_LABEL: kept})
            if cites := row.get("cites"):
                self._cite_owner(owner, cites)
            unlabelled = False
            if INCIDENT_LABEL not in agent.get("labels", ()):  # the label is what the covering read selects owners by
                labelled = self._apply(
                    owner, {"labels": [*agent.get("labels", ()), INCIDENT_LABEL]}, "", again=self.incidents_requested
                )
                unlabelled = labelled.transient  # a locked board: the request stays and the retry labels the owner
                if not (labelled.ok or labelled.transient):
                    logger.warning("task actor: the incident %s could not label %s: %s", source, owner, labelled.output)
            locked = self._park_finders(owner, source, set(finders_of(row)), failing) or unlabelled or untold
            if row["type"] == GLOBAL:
                locked = self._block_each_waiting(owner, source) or locked
        # published once, to every session subscribed to its topic: a join's finder found it, so a join publishes nothing
        if self._publish is None or row["type"] == GLOBAL or kept.get("published"):
            return not locked
        body: dict[str, Any] = {
            "type": row["type"],
            "key": row["key"],
            "finder": row["finder"],
            "task": owner,
            "at": int(row["at"]),
        }
        try:
            self._publish(subject, json.dumps(body).encode())
        except Exception:  # the next open of the incident publishes it again
            logger.exception("task actor: the incident %s was not published", source)
            return not locked
        if not kept.get("published"):
            with self._lock:  # the park above added to the record `kept` was read from
                recorded = self._memory.of(owner).get(INCIDENT_LABEL) or kept
                self._memory.keep(owner, **{INCIDENT_LABEL: {**recorded, "published": True}})
        return not locked

    def block_waiting(self: TaskActor, names: Sequence[str]) -> None:
        """Record on each of `names` that waits on other tasks the owner of every open `global` incident holding it that
        its holder did not find: a task that enters Waiting, or is found there at the start, after the incident opened."""
        with self._lock:
            incidents = [
                (owner["id"], scope, self._dependency_closure(owner["id"]))
                for owner, scope in self._open_incidents()
                if topic_of(scope["source"]) == GLOBAL
            ]
            if not incidents:
                return
            for name in names:
                holder = self._holder(name)
                sources = {
                    owner: scope["source"]
                    for owner, scope, waits_on in incidents
                    if name != owner and name not in waits_on and not (holder and holder in finders_of(scope))
                }
                if sources:
                    self._block(name, sources, lambda name=name: self.block_waiting([name]))

    def _block_each_waiting(self: TaskActor, owner: str, source: str) -> bool:
        """Record the `global` incident's `owner` on each Waiting task but it and those it depends on; whether a locked
        board left one out."""
        exempt = {owner, *self._dependency_closure(owner)}
        waiting = [
            agent["id"]
            for agent in self._feed.open_tasks({"labels"})
            if agent["state"] == self._feed.roles.waiting and agent["id"] not in exempt
        ]
        return any([self._block(name, {owner: source}, self.incidents_requested) for name in waiting])

    def _block(self: TaskActor, name: str, sources: Mapping[str, str], again: Callable[[], None]) -> bool:
        """Add each owner of `sources` that the Waiting task `name` does not wait on yet to what it waits on; whether a
        locked board refused it, which `again` retries. An event or milestone the task waits on stays: it is released
        only once that and every owner have cleared."""
        agent = self._feed.task(name, lean=True)
        if agent is None or agent["state"] != self._feed.roles.waiting:
            return False
        waits = list(agent.get("dependencies", ()))
        if not (added := {owner: source for owner, source in sources.items() if owner not in waits}):
            return False
        comment = (
            f"Waiting on {', '.join(added)} too: {', '.join(map(incident_name, added.values()))} holds every task; "
            "it is released when its other blockers clear too."
        )
        written = self._apply(name, incident_park.changes(waits, added), comment, again=again)
        if written.ok:
            for owner in added:
                self._record_parked(owner, [name])
        elif not written.transient:
            logger.warning("task actor: %s was not made to wait on %s: %s", name, ", ".join(added), written.output)
        return written.transient

    def _cite_owner(self: TaskActor, owner: str, refs: Sequence[str]) -> None:
        # the UUID comes from the board's record: an owner just filed is not in the feed yet
        if uuid := str((self._read(owner) or {}).get("uuid") or ""):
            self._cite(owner, uuid, refs)
        else:
            logger.warning("task actor: %s has no uuid, so its incident's refs %s were not linked", owner, refs)

    def _park_finders(self: TaskActor, owner: str, source: str, finders: set[str], failing: bool) -> bool:
        """Park on `owner` each task a session that opens or joins the incident now (`finders`) holds, in Ready, Waiting, the working
        lane or Needs attention for no progress, that does not wait on it yet: never the owner or a task it depends on
        directly or transitively. With `failing`, only one whose own open pull request's checks read failing. A session
        subscribed to the topic judges its own hold, so no other task is parked here (`_block_each_waiting` records a
        `global` incident on the tasks already Waiting). Whether a locked board left one unparked:
        its retry opens the incident again."""
        exempt = {owner, *self._dependency_closure(owner)}
        comment = (
            f"Waiting on {owner}: this task's session found {incident_name(source)}; "
            f"it is released when {owner} is Done."
        )
        locked = False
        lanes = (self._feed.roles.ready, self._feed.roles.waiting, self._feed.roles.working)
        for agent in self._feed.open_tasks():
            name, waits = agent["id"], list(agent.get("dependencies", ()))
            parkable = agent["state"] in lanes or (
                agent["state"] == self._feed.roles.attention and derivation.no_progress_ask(agent)
            )
            if name in exempt or owner in waits or not parkable:
                continue
            holder = self._holder(name)
            if not holder or holder not in finders:
                continue
            if failing and derivation.pr_checks_failed(self._port, self._feed.task(name, lean=True) or agent) is None:
                continue
            changes = incident_park.changes(waits, {owner: source})
            changes["startCriteria"] = []  # a finder's park replaces any event the task waited on
            written = self._apply(name, changes, comment, again=self.incidents_requested)
            if written.ok:
                self._record_parked(owner, [name])  # now: a retry after a restart skips a task that waits on `owner`
            locked = locked or written.transient
        return locked
