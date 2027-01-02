"""The docs, milestones, machines and policies of `/api/v1`: a page of each that a filter keeps, and one by id or name,
an archived one too."""

from collections.abc import Callable, Collection, Mapping
from datetime import UTC, datetime
from functools import cache
from typing import TYPE_CHECKING, Any

from pydantic.alias_generators import to_camel

from starpulse.actor.model.lane_moves import unread
from starpulse.board import NativeBoard
from starpulse.board.model.bindings import policy_of, waits_of
from starpulse.board.model.board_feed import BoardFeed
from starpulse.contracts.api.declared import PAGE_SIZE
from starpulse.contracts.api.dto.errors import NotHere
from starpulse.contracts.api.dto.machine_definition import MachineRecord
from starpulse.contracts.api.dto.pages import MachineRow
from starpulse.contracts.api.dto.v1.records import (
    DocRecordV1,
    DocSummaryV1,
    DocsV1,
    MilestonesV1,
    MilestoneV1,
    PoliciesV1,
    PolicyV1,
    RecordsRequestV1,
)
from starpulse.contracts.api.dto.v1.shared import (
    HarnessModelDetailV1,
    HarnessModelListRequestV1,
    HarnessModelsV1,
    HarnessModelV1,
    InvalidPageToken,
)
from starpulse.contracts.api.dto.v1.tasks import (
    CheckResultDetailV1,
    CheckResultListRequestV1,
    CheckResultsV1,
    CheckResultV1,
    CommentListRequestV1,
    CommentsV1,
)
from starpulse.contracts.requests.filters import Term
from starpulse.event_log.machines.machine_store import MachineStore
from starpulse.event_log.store.check_results import CheckResults
from starpulse.event_log.store.machine_registry import active_versions
from starpulse.event_log.store.policy_registry import PolicyRegistry, PolicyVersion
from starpulse.views.application.queries.list_filter import list_filter, matches, scoped
from starpulse.views.application.queries.page_tokens import NAMED, NUMBERED, following_of, page_place, page_token
from starpulse.views.model.etags import doc_etag, milestone_etag
from starpulse.views.model.identity import served
from starpulse.views.model.machine_shape import held_machines, machine_row
from starpulse.views.model.machine_shape import record as shaped

if TYPE_CHECKING:  # annotation only
    from starpulse.sessions.ports.harness import Detected

#: The most records a page holds in each view, held inside the 200 ms endpoint budget, never above 250.
MAX_SIZE = {
    "docs": {"BASIC": 100, "FULL": 100},
    "milestones": {"BASIC": 250, "FULL": 250},
    "machines": {"BASIC": 250, "FULL": 25},
    "policies": {"BASIC": 250, "FULL": 250},
    "checkResults": {"BASIC": 250, "FULL": 100},  # a row's `details` may hold 64 KiB
    "harnessModels": {"BASIC": 250, "FULL": 250},
}
MAX_COMMENTS = 250
#: `to_camel` once a name: its regexes on every record were a seventh of a milestone list's CPU.
_camel = cache(to_camel)

Documents = Mapping[str, Mapping[str, Any]]


def size_of(maximum: int, asked: int | None) -> int:
    return min(asked or PAGE_SIZE, maximum)


def doc_view(record: Mapping[str, Any], view: str) -> DocSummaryV1:
    """`record` as the board reads a doc, in `view`."""
    stamps = {"createdOn": _stamped(record["created_date"]), "updatedOn": _stamped(record["updated_date"])}
    model = DocRecordV1 if view == "FULL" else DocSummaryV1
    written = _camel_cased(record, "archived_on", "archive_reason", "created_by", "updated_by")
    return model.model_validate(served(record) | stamps | written | {"etag": doc_etag(record)})


def milestone_view(record: Mapping[str, Any]) -> MilestoneV1:
    """`record` as the board reads a milestone, which both views hold."""
    stamps = _camel_cased(record, "created_on", "updated_on", "archived_on", "closed_on", "created_by", "updated_by")
    stamps |= _camel_cased(record, "archive_reason")
    return MilestoneV1.model_validate(served(record) | stamps | {"etag": milestone_etag(record)})


def _camel_cased(record: Mapping[str, Any], *fields: str) -> dict[str, Any]:
    """`fields` of `record` under their `/api/v1` names."""
    return {_camel(field): record[field] for field in fields}


def _stamped(written: str) -> datetime | None:
    """The time a doc's front matter writes, in UTC when it names no offset; None for one it does not write."""
    try:
        at = datetime.fromisoformat(written)
    except ValueError:
        return None
    return at if at.tzinfo else at.replace(tzinfo=UTC)


def _numbered(read: Callable, resource: str, asked: RecordsRequestV1) -> tuple[list, str, int]:
    """The records of the page `asked` for of a list the board `read`s by place, the next page's token and the total."""
    groups = scoped(list_filter(resource, asked.filter))
    after = page_place(asked.pageToken, asked.filter, NUMBERED)[:-1] if asked.pageToken else None
    size = size_of(MAX_SIZE[resource][asked.view], asked.pageSize)
    found, total = read(groups, after, size + 1)
    page = found[:size]
    token = page_token(page[-1][0], asked.filter) if len(found) > size else ""
    return [record for _, record in page if record is not None], token, total


def list_docs(asked: RecordsRequestV1, board: NativeBoard) -> DocsV1:
    records, token, total = _numbered(board.docs_page, "docs", asked)
    docs = [doc_view(record, asked.view) for record in records]
    return DocsV1(docs=docs, nextPageToken=token, totalSize=total)


def list_milestones(asked: RecordsRequestV1, board: NativeBoard) -> MilestonesV1:
    records, token, total = _numbered(board.milestones_page, "milestones", asked)
    found = [milestone_view(record) for record in records]
    return MilestonesV1(milestones=found, nextPageToken=token, totalSize=total)


def list_harness_models(asked: HarnessModelListRequestV1, found: Detected, harness: str) -> HarnessModelsV1:
    """The page `asked` for of the models `found` on `harness`, in the order its program lists them."""
    start = 0
    if asked.pageToken:  # the list takes no filter, so a token is tied to its harness and the last model it answered
        after = page_place(asked.pageToken, harness, NAMED)[0]
        if (at := next((i for i, model in enumerate(found.models) if model.model == after), None)) is None:
            raise InvalidPageToken().refused()
        start = at + 1
    size = size_of(MAX_SIZE["harnessModels"][asked.view], asked.pageSize)
    page = found.models[start : start + size]
    token = page_token((page[-1].model,), harness) if start + size < len(found.models) else ""
    full = asked.view == "FULL"
    listed = [
        HarnessModelDetailV1(name=m.name, model=m.model, **({"models": dict(m.models)} if m.models else {}))
        if full
        else HarnessModelV1(name=m.name, model=m.model)
        for m in page
    ]
    unread = {} if found.unread is None else {"modelsUnread": found.unread}
    return HarnessModelsV1(models=listed, nextPageToken=token, totalSize=len(found.models), **unread)


def list_check_results(asked: CheckResultListRequestV1, results: CheckResults, uuid: str) -> CheckResultsV1:
    """The page `asked` for of the check results of the Task `uuid`, oldest first."""
    # the list takes no filter, so a token is tied to its task where another list's is tied to its filter
    after = page_place(asked.pageToken, uuid, NAMED)[0] if asked.pageToken else ""
    size = size_of(MAX_SIZE["checkResults"][asked.view], asked.pageSize)
    full = asked.view == "FULL"
    rows, total = results.page(uuid, after, size + 1, detailed=full)  # one past: whether another follows
    page = rows[:size]
    token = page_token((page[-1]["id"],), uuid) if len(rows) > size else ""
    model = CheckResultDetailV1 if full else CheckResultV1
    found = [model.model_validate({_camel(field): value for field, value in row.items()}) for row in page]
    return CheckResultsV1(checkResults=found, nextPageToken=token, totalSize=total)


def list_comments(asked: CommentListRequestV1, board: NativeBoard, uuid: str) -> CommentsV1:
    """The page `asked` for of the comments of the Task `uuid`, oldest first."""
    groups = list_filter("comments", asked.filter)
    after = 0
    if asked.pageToken:
        after, paged, _ = page_place(asked.pageToken, asked.filter, NUMBERED)
        if paged != uuid:
            raise InvalidPageToken().refused()
    size = size_of(MAX_COMMENTS, asked.pageSize)
    found, total = board.comments_page(uuid, groups, after, size + 1)
    page = found[:size]
    token = page_token((page[-1]["n"], uuid), asked.filter) if len(found) > size else ""
    return CommentsV1.model_validate({"comments": page, "nextPageToken": token, "totalSize": total})


def _archived_asked(groups: list[list[Term]]) -> bool:
    return any(term.field == "archived" for group in groups for term in group)


class Machines:
    """The active machines of the store and those only `feed` draws, read from `documents`, and the retired ones."""

    def __init__(
        self,
        store: MachineStore | None,
        feed: BoardFeed,
        documents: Callable[[], Documents] | None,
        retired: bool,
    ) -> None:
        self.active: Documents = dict(store.active_definitions()) if store else {}
        #: Each stored machine's etag, its version's hash: the active one, or a retired one's last.
        self.etags: dict[str, str] = dict(store.read(active_versions)) if store else {}
        #: Each stored machine's row id.
        self.ids: dict[str, str] = store.ids() if store else {}
        self.held = held_machines(self.active, feed.machines, documents)
        found = store.retired_definitions() if store and retired else {}
        self.retired = {name: document for name, (_, document, _) in found.items() if name not in self.held}
        self.etags |= {name: found[name][0] for name in self.retired}
        self.reasons = {name: found[name][2] for name in self.retired}

    def _known(self, name: str) -> Documents:
        return {**self.active, name: self.retired[name]} if name in self.retired else self.held[name]

    def row(self, name: str) -> MachineRow:
        return machine_row(name, self._known(name), self.etags.get(name), self.reasons.get(name), self.ids.get(name))

    def retired_record(self, name: str) -> MachineRecord:
        known = self._known(name)
        held = {"id": self.ids.get(name), "etag": self.etags[name], "archiveReason": self.reasons[name]}
        return MachineRecord.model_validate(shaped(name, known) | held)


def machines_listed(
    asked: RecordsRequestV1,
    store: MachineStore | None,
    feed: BoardFeed,
    documents: Callable[[], Documents] | None,
) -> tuple[Machines, list[str], str, int]:
    """The machines read, the names of the page `asked` for, the next page's token and the total."""
    groups = list_filter("machines", asked.filter)
    machines = Machines(store, feed, documents, _archived_asked(groups))
    flagged = [(name, False) for name in machines.held] + [(name, True) for name in machines.retired]
    kept = sorted(name for name, archived in flagged if matches({"name": name, "archived": archived}, scoped(groups)))
    size = size_of(MAX_SIZE["machines"][asked.view], asked.pageSize)
    page, token = following_of([((name,), name) for name in kept], size, asked.pageToken, asked.filter, NAMED)
    return machines, page, token, len(kept)


def _unread_watches(document: Mapping[str, Any]) -> dict[str, Any]:
    """`unreadWatches` of the policy `document`, left out when the task actor reads every watch row it declares."""
    rows = unread(waits_of(policy_of(document["bindings"])))
    return {"unreadWatches": [{"lane": lane, "fact": fact} for lane, fact in rows]} if rows else {}


def _policies(found: Collection[PolicyVersion], registry: PolicyRegistry) -> list[PolicyV1]:
    enabled = registry.enabled_adapters() if found else set()
    # a version hashes what a caller can edit, so it is the etag
    return [
        PolicyV1.model_validate(
            registry.shown(each, enabled)
            | {"etag": each.version, "archiveReason": each.archive_reason}
            | _unread_watches(each.document)
        )
        for each in found
    ]


def list_policies(asked: RecordsRequestV1, registry: PolicyRegistry | None) -> PoliciesV1:
    groups = list_filter("policies", asked.filter)
    flagged = [(found, False) for found in registry.governing()] if registry else []
    if registry and _archived_asked(groups):
        flagged += [(found, True) for found in registry.retired()]
    kept = sorted(
        ((found.document["name"],), found)
        for found, archived in flagged
        if matches({"name": found.document["name"], "on": found.document["on"], "archived": archived}, scoped(groups))
    )
    size = size_of(MAX_SIZE["policies"][asked.view], asked.pageSize)
    page, token = following_of(kept, size, asked.pageToken, asked.filter, NAMED)
    policies = _policies(page, registry) if registry else []
    return PoliciesV1(policies=policies, nextPageToken=token, totalSize=len(kept))


def one_policy(ref: str, registry: PolicyRegistry | None) -> PolicyV1:
    """The policy `ref` names by name or id, its last version where it is archived; a 404 for none."""
    if registry and (found := registry.find(ref)):
        return _policies([found[0]], registry)[0]
    raise NotHere(noun="policy", ref=ref).refused()
