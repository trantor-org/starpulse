"""`GET /api/v1/alertOwnerTasks` (`pageSize`, `pageToken`): the pairs `starpulse_alert_owner_task` serves, by alert then
task key."""

from pydantic import TypeAdapter
from starlette.requests import Request

from starpulse.board.adapters.alert_owner_metrics import alert_owner_tasks
from starpulse.contracts.api.dto.v1_records import AlertOwnerTaskListRequestV1, AlertOwnerTaskListV1
from starpulse.views.adapters.inbound.api.answering import answers, query, seams
from starpulse.views.application.commands.guard import checked_query
from starpulse.views.application.queries.page_tokens import following_of
from starpulse.views.application.queries.record_reads_v1 import size_of

#: The most rows an answer holds.
_MAX_SIZE = 250
#: A `pageToken`'s parts: the alert and task key of the last row sent, and the empty filter.
_TOKEN = TypeAdapter(tuple[str, str, str])


@answers("v1_alert_owner_tasks")
def listed(request: Request) -> AlertOwnerTaskListV1:
    api = seams(request)
    feed, asked = api.feed, checked_query(AlertOwnerTaskListRequestV1, query(request))
    pairs = alert_owner_tasks(
        feed.scheduled_tasks(),
        api.services.alert_owner_prefix,
        feed.roles.resting_end,
        feed.roles.final,
        feed.closed_referrers,
    )
    placed = sorted(((alert, card["id"]), (alert, card)) for alert, card in pairs)
    page, token = following_of(placed, size_of(_MAX_SIZE, asked.pageSize), asked.pageToken, "", _TOKEN)
    items = [
        {
            "alert": alert,
            "taskId": card["uuid"],
            "key": card["id"],
            "title": card["title"],
            "state": card["state"],
            "createdOn": card["created"],
        }
        for alert, card in page
    ]
    return AlertOwnerTaskListV1.model_validate({"items": items, "nextPageToken": token, "totalSize": len(placed)})
