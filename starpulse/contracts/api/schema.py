"""The JSON Schema of every body, as `api.schema.json` holds it."""

import json
from pathlib import Path
from typing import Any

from pydantic.json_schema import GenerateJsonSchema

from starpulse.contracts.api._base import _Api
from starpulse.contracts.api.dto.admin import Admin
from starpulse.contracts.api.dto.dag import DagBody, Jobs
from starpulse.contracts.api.dto.errors import (
    ApiError,
    BadGateway,
    BadRequest,
    Conflict,
    DeliveredElsewhere,
    Forbidden,
    NotFound,
    NotHolder,
    NotLive,
    SkillBadRequest,
    SkillConflict,
    SkillRefusal,
    StaleEdit,
    TooLarge,
    Unauthorized,
    Unavailable,
    Unimplemented,
    Unprocessable,
    UnrecognisedUrl,
    UnsupportedMedia,
    WindowTooLong,
)
from starpulse.contracts.api.dto.graphql import GraphqlGone, GraphqlNotFound, GraphqlRequest, GraphqlResponse, ViewShown
from starpulse.contracts.api.dto.harnesses import Harnesses
from starpulse.contracts.api.dto.milestones import (
    Docs,
    DocRecord,
    Milestones,
    MilestoneRecord,
    RetiredTasks,
    TaskRecords,
)
from starpulse.contracts.api.dto.links import Link
from starpulse.contracts.api.dto.machine_definition import MachineRecord
from starpulse.contracts.api.dto.pages import DailyReports, DonePage, MachinePage
from starpulse.contracts.api.dto.report import ContractReport, ReadyReport
from starpulse.contracts.api.dto.requests import (
    CreateRequest,
    DailyReportListRequest,
    DocCreateRequest,
    DocListRequest,
    DocPutRequest,
    HarnessesRequest,
    IncidentRequest,
    JobListRequest,
    MachineListRequest,
    MilestoneCreateRequest,
    MilestoneListRequest,
    MilestonePutRequest,
    StartRequest,
    StepsRequest,
    TaskPutRequest,
)
from starpulse.contracts.api.dto.results import (
    Accepted,
    Archived,
    Completed,
    Created,
    CreatedEach,
    DuplicatesChecked,
    Dispatched,
    Edited,
    FreezeRequested,
    MachineRetired,
    MachineAccepted,
    Parked,
    Reopened,
    Restored,
    Retired,
    Started,
    TakenOver,
)
from starpulse.contracts.api.dto.search import SearchResults
from starpulse.contracts.api.dto.snapshot import Snapshot
from starpulse.contracts.api.dto.trajectories import Trajectories
from starpulse.contracts.api.dto.transitions import (
    Spend,
)


class ApiContract(_Api):
    """The root of `api.schema.json`: every body as a property, so the generated types name each one."""

    snapshot: Snapshot
    donePage: DonePage
    machines: MachinePage
    dailyReports: DailyReports
    machineDetail: MachineRecord
    graphqlResponse: GraphqlResponse
    viewShown: ViewShown
    searchResults: SearchResults
    spend: Spend
    trajectories: Trajectories
    harnesses: Harnesses
    admin: Admin
    contractReport: ContractReport
    readyReport: ReadyReport
    jobs: Jobs
    job: DagBody
    taskRecords: TaskRecords
    milestones: Milestones
    milestoneRecord: MilestoneRecord
    docs: Docs
    docRecord: DocRecord
    retiredTasks: RetiredTasks
    requests: list[
        StartRequest
        | StepsRequest
        | CreateRequest
        | TaskPutRequest
        | MilestoneCreateRequest
        | MachineRecord
        | JobListRequest
        | MachineListRequest
        | MilestoneListRequest
        | MilestonePutRequest
        | DocCreateRequest
        | DocListRequest
        | DailyReportListRequest
        | DocPutRequest
        | GraphqlRequest
        | HarnessesRequest
        | IncidentRequest
    ]
    answers: list[
        Edited
        | Archived
        | Restored
        | Retired
        | TakenOver
        | Completed
        | Reopened
        | Dispatched
        | Parked
        | FreezeRequested
        | Created
        | CreatedEach
        | DuplicatesChecked
        | MachineAccepted
        | MachineRetired
        | Started
        | Accepted
        | ApiError
        | SkillRefusal
        | StaleEdit
        | WindowTooLong
        | Link
        | NotHolder
        | NotLive
        | DeliveredElsewhere
        | UnrecognisedUrl
        | BadRequest
        | SkillBadRequest
        | Forbidden
        | NotFound
        | Conflict
        | SkillConflict
        | TooLarge
        | Unauthorized
        | UnsupportedMedia
        | Unprocessable
        | Unimplemented
        | BadGateway
        | Unavailable
        | GraphqlNotFound
        | GraphqlGone
    ]


#: Where the schema is written: beside `machine.schema.json` in `schemas/`, with the adapter contracts, which ship.
SCHEMA = Path(__file__).parents[2] / "schemas" / "api.schema.json"


class _Generator(GenerateJsonSchema):
    """Titles only models: a field title would make json-schema-to-typescript name a type for each field."""

    def field_title_should_be_set(self, schema: Any) -> bool:
        return False


def schema() -> str:
    """The JSON Schema of every body, as the file `SCHEMA` holds it."""
    document = ApiContract.model_json_schema(by_alias=True, schema_generator=_Generator)
    return json.dumps(document, indent=2, sort_keys=True) + "\n"
