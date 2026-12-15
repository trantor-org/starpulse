"""Opening incidents and parking the tasks they reach."""

import json
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from starpulse.actor.adapters.inbound.task_actor_shared import logger
from starpulse.actor.model import derivation, incident_park
from starpulse.event_log import incident_requests
from starpulse.event_log.incident_scope import INCIDENT_LABEL, Reach, chosen, dependency_closure, holds, token
from starpulse.event_log.incident_scope import finders as finders_of

if TYPE_CHECKING:  # annotation only
    from starpulse.actor.adapters.inbound.task_actor import TaskActor
lazy from starpulse.sessions.identity import same_session


class IncidentMixin:
    def _init_incident(
        self,
        cite: Callable[[str, str, Sequence[str]], None],
        publish: Callable[[str, bytes], None] | None,
        incidents: Mapping[str, Reach],
        create: Callable[[str, str], str | None] | None,
    ) -> None:
        #: Files the owner task of an incident from its title and source and answers its id; None files none.
        self._create = create
        #: The owner this actor filed for each incident source, until the feed reports it: a second open in that gap joins it.
        self._made: dict[str, str] = {}
        #: Sends an incident's subject and body to NATS (`[bridge]` on); None publishes none.
        self._publish = publish
        #: Each incident type's default scope (`[bridge.incidents.<type>]`).
        self._incidents = incidents
        #: Stores each ref a task lacks as a `cites` link of it, given the task's name and UUID.
        self._cite = cite

    def _park_claimed(self: TaskActor, name: str) -> None:
        # run once the claim's derivation ends: its reads still show the lane the claim left
        self._park_on_covering(name)

    def _park_on_covering(self: TaskActor, name: str) -> bool:
        """Park a claimed, releasing or Ready task on the owner of each open incident whose scope covers it, so it never
        starts into the fault and Ready holds only startable work; whether it must not start now."""
        with self._lock:
            agent = self._feed.task(name, lean=True)
            roles = self._feed.roles
            if agent is None or agent["state"] not in (roles.working, roles.waiting, roles.ready):
                return False
            waits = list(agent.get("dependencies", ()))
            owners = [owner for owner in self._covering_blockers(name) if owner not in waits]
            if not owners:
                return False
            sources = {owner: self._memory.of(owner)[INCIDENT_LABEL]["source"] for owner in owners}
            written = self._apply(
                name,
                incident_park.changes(waits, self._dependency_kinds(name), sources),
                "Waiting on "
                + ", ".join(f"{owner}: {source} reaches this task" for owner, source in sources.items())
                + "; released when each is Done.",
            )
            if written.ok:
                for owner in owners:
                    self._record_parked(owner, [name])
            self._unsettled = (
                self._unsettled or written.transient
            )  # a locked board: the next pass judges the start anew
            return written.ok or written.transient

    def _dependency_kinds(self: TaskActor, name: str) -> Mapping[str, Any]:
        return (self._read(name) or {}).get("dependencyKinds") or {}

    def _record_parked(self: TaskActor, owner: str, names: Iterable[str]) -> None:
        # under the lock: a memory write replaces the task's whole record
        if incident := self._memory.of(owner).get(INCIDENT_LABEL):
            self._memory.keep(owner, **{INCIDENT_LABEL: incident_park.with_parked(incident, list(names))})

    def incidents_requested(self: TaskActor) -> None:
        """Make each incident open an agent asked for, then take the request back: the actor records the incident on its
        owner task, parks on that owner the Ready, Waiting and held working tasks its scope covers, and publishes it. A
        second open of an incident an open owner already records joins that owner, parking only a task not yet waiting
        on it."""
        if self._state is None:
            return
        for source, row in incident_requests.requested(self._state).items():
            if self._open_incident(source, row):  # a locked board keeps the request, which its own retry makes again
                incident_requests.withdraw(self._state, source, row["at"])

    def covering(self: TaskActor, name: str) -> list[str]:
        """The owner of each open incident whose scope selects `name`, whatever its lane: none covers its own owner or a
        task an owner depends on, directly or through another dependency, an incident narrowed to failing pull requests covers none, and an owner's Done closes
        its incident."""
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
        """Each open task recording an incident, with the incident's scope."""
        for owner in self._feed.open_tasks():
            if scope := self._incident_scope(owner):
                yield owner, scope

    def _incident_scope(self: TaskActor, owner: Mapping[str, Any] | None) -> dict[str, Any] | None:
        # the scope of the incident the open task `owner` records, until it is Done
        if owner is None or INCIDENT_LABEL not in owner.get("labels", ()) or owner["state"] == self._feed.roles.done:
            return None
        return self._memory.of(owner["id"]).get(INCIDENT_LABEL)

    def _incident_owner(self: TaskActor, source: str, row: Mapping[str, Any]) -> str | None:
        """The open task the incident `source` waits on: the owner an open incident records, else the `--owner` task the
        request names, else the one this actor filed that the feed has not yet reported, else a new one."""
        done = self._feed.roles.done
        if recorded := next((each["id"] for each, kept in self._open_incidents() if kept["source"] == source), None):
            self._made.pop(source, None)
            return recorded
        if given := row.get("owner"):
            agent = self._feed.task(given, lean=True)
            return given if agent is not None and agent["state"] != done else None
        made = self._made.get(source)
        if made and (kept := self._read(made)) is not None and kept.get("status") != done:
            return made
        if self._create is not None and (owner := self._create(f"Incident {row['type']} {row['key']}", source)):
            self._made[source] = owner
            return owner
        return None

    def _open_incident(self: TaskActor, source: str, row: Mapping[str, Any]) -> bool:
        """Make the open `row` asks for; False while a locked board left a task unparked, so the request must stay."""
        failing = bool(row.get("failingPull"))
        # the scope the open passed (`--kinds`/`--areas`) replaces the type's
        reach = chosen(row.get("kinds"), row.get("areas"), self._incidents.get(row["type"]))
        if reach is None:
            logger.warning("task actor: the incident %s selects no kind or area, so it was not opened", source)
            return True
        with self._lock:
            owner = self._incident_owner(source, row)
            if owner is None:
                logger.warning("task actor: the incident %s has no open owner task and none was filed", source)
                return True
            agent = self._feed.task(owner, lean=True) or {
                "labels": [INCIDENT_LABEL]
            }  # a filed owner is not in the feed yet
            scope = {
                "source": source,
                "finder": row["finder"],
                "at": row["at"],
                "kinds": list(reach.kinds),
                "areas": list(reach.areas),
                **({"failingPull": True} if failing else {}),
            }
            recorded = self._memory.of(owner).get(INCIDENT_LABEL)
            if (
                recorded and recorded["source"] != source
            ):  # one owner holds one incident: another's scope must not stand for it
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
            finders = set(finders_of(kept))
            stored = Reach(tuple(kept["kinds"]), tuple(kept["areas"]))  # a join keeps the scope the first open recorded
            parked, locked = self._park_on_incident(owner, source, stored, finders, failing)
            locked = locked or unlabelled
        # a join publishes only when it parked a task, and then names those holders alone, unless no publish of the
        # incident has gone out yet
        if (
            self._publish is None
            or row["type"] == incident_requests.BOARD_DOWN
            or (kept.get("published") and not parked)
        ):
            return not locked
        body: dict[str, Any] = {
            "type": row["type"],
            "key": row["key"],
            "finder": row["finder"],
            "task": owner,
            "at": int(row["at"]),
            **(
                {"parked": [token(holder) for holder in parked.values() if holder]}
                if failing or kept.get("published")
                else {}
            ),
        }
        try:
            self._publish(source, json.dumps(body).encode())
        except Exception:  # the next open of the incident publishes it again
            logger.exception("task actor: the incident %s was not published", source)
            return not locked
        if not kept.get("published"):
            with self._lock:  # the park above added to the record `kept` was read from
                recorded = self._memory.of(owner).get(INCIDENT_LABEL) or kept
                self._memory.keep(owner, **{INCIDENT_LABEL: {**recorded, "published": True}})
        return not locked

    def _cite_owner(self: TaskActor, owner: str, refs: Sequence[str]) -> None:
        # the UUID comes from the board's record: an owner just filed is not in the feed yet
        if uuid := str((self._read(owner) or {}).get("uuid") or ""):
            self._cite(owner, uuid, refs)
        else:
            logger.warning("task actor: %s has no uuid, so its incident's refs %s were not linked", owner, refs)

    def _park_on_incident(
        self: TaskActor, owner: str, source: str, reach: Reach, finders: set[str], failing: bool
    ) -> tuple[dict[str, str], bool]:
        """Park on `owner` each Ready task, Waiting task, held working task and one parked for no progress `reach` selects that does
        not wait on it yet: never the owner, a task it depends on directly or transitively, or, unless `failing`, a task a session that opened
        the incident holds. With `failing`, only a task whose own open pull request's checks read failing.
        Answers each parked task's holder, empty for one nobody holds, and whether a locked board left one unparked: its
        retry opens the incident again."""
        exempt = {owner, *self._dependency_closure(owner)}
        comment = f"Waiting on {owner}: {source} reaches this task; it is released when {owner} is Done."
        parked: dict[str, str] = {}
        locked = False
        lanes = (self._feed.roles.ready, self._feed.roles.waiting, self._feed.roles.working)
        for agent in self._feed.open_tasks():
            name, waits = agent["id"], list(agent.get("dependencies", ()))
            parkable = agent["state"] in lanes or (
                agent["state"] == self._feed.roles.attention and derivation.no_progress_ask(agent)
            )
            if name in exempt or owner in waits or not parkable or not reach.selects(agent):
                continue
            holder = self._holder(name)
            if agent["state"] == self._feed.roles.working and not holder:
                continue
            # a finder's task is spared unless `failing`: its own failing pull request is what it found
            if not failing and any(same_session(holder, finder) for finder in finders):
                continue
            if failing and derivation.pr_checks_failed(self._port, self._feed.task(name, lean=True) or agent) is None:
                continue
            changes = incident_park.changes(waits, self._dependency_kinds(name), {owner: source})
            written = self._apply(name, changes, comment, again=self.incidents_requested)
            if written.ok:
                parked[name] = holder
                self._record_parked(owner, [name])  # now: a retry after a restart skips a task that waits on `owner`
            locked = locked or written.transient
        return parked, locked
