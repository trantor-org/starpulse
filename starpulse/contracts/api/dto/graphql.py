"""`/graphql` and the views' stored queries."""

from typing import Any

from pydantic import Field, JsonValue, SerializeAsAny, SkipValidation, model_validator

from starpulse.contracts.api._base import _Api, _Request
from starpulse.contracts.api.dto.task_graph import GraphBoard, GraphTask, OccurrencePage, PullRequest, SchedulerRead, TaskPage


class GraphqlRequest(_Request):
    """`POST /graphql`: one GraphQL document and the operation of it to run."""

    query: str = Field(description="The GraphQL document: a fragment and the named queries a view stores.")
    operationName: str | None = Field(None, description="The operation of the document to run.")
    variables: dict[str, JsonValue] | None = Field(None, description="The values of the operation's variables.")


class GraphqlError(_Api):
    """One error a query met, as the GraphQL over HTTP spec names its fields."""

    message: str
    locations: list[dict[str, int]] | None = None
    path: list[str | int] | None = None
    extensions: dict[str, Any] | None = Field(None, description="Machine-readable detail; `code` is `REREAD` for a lost stream position.")


class GraphqlData(_Api):
    """The data a query asked for: each Query root field it selected, as its model; a field the query left out is absent."""

    tasks: TaskPage | None = None
    task: GraphTask | None = None
    occurrences: OccurrencePage | None = None
    pull: PullRequest | None = None
    finished: list[str] | None = None
    doneWithSource: list[str] | None = None
    board: GraphBoard | None = None
    scheduler: SchedulerRead | None = None


class GraphqlResponse(_Api):
    """`POST /graphql`: the data the query asked for, and the errors it met; a query the schema refuses has errors only."""

    data: SkipValidation[SerializeAsAny[GraphqlData | None]] = Field(None, description="Only the fields the query selected, each as the model describes it; the server sends the answer as the query shaped it, unchecked against these models.")
    errors: list[GraphqlError] | None = None

    @model_validator(mode="after")
    def _answers(self) -> GraphqlResponse:
        if not self.model_fields_set:
            raise ValueError("a GraphQL response names data, errors or both")
        return self


class GraphqlBadRequest(GraphqlResponse):
    """A 400: the body or the subscription is refused."""


class GraphqlTooLarge(GraphqlResponse):
    """A 413: the body is over the size limit."""


class GraphqlNotFound(GraphqlResponse):
    """A 404: a subscription for something the server holds none of."""


class GraphqlGone(GraphqlResponse):
    """A 410: the stream position the client resumes from is no longer held; its error code is `REREAD`."""


class ViewShown(_Api):
    """`GET /api/views/<id>`: the one GraphQL document a view stores in `starpulse.toml`."""

    name: str
    query: str
