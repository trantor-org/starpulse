"""Every harness's sessions, keyed by task, as `/api/v1/sessions` and the page's stream read them, and what a session
itself calls: `:report` and `:collect`, what its harness's hooks post to `/api/v1/sessions:hook` and what its status
line posts to `/api/v1/accounts/{name}:reportUsage`."""

import logging
import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from pydantic import TypeAdapter, ValidationError
from pydantic_core import from_json
from starlette.requests import Request

from starpulse.contracts.api.dto.errors import NotHere, SessionsUnavailable, UnknownSession, Unprocessable
from starpulse.contracts.api.dto.v1.sessions import (
    ReportedUsage,
    SessionHookAnswerV1,
    SessionMessagesV1,
    SessionReportV1,
)
from starpulse.contracts.sessions.signals import Signal
from starpulse.contracts.values.store_values import SessionReport
from starpulse.event_log.outbox.stream import Unavailable
from starpulse.event_log.sessions import helpers as kept_helpers
from starpulse.event_log.sessions import switched
from starpulse.event_log.sessions import tasks as session_tasks
from starpulse.sessions import hook_rules
from starpulse.sessions.ports.notify import Registration
from starpulse.views.adapters.inbound.api.answering import query, seams
from starpulse.views.adapters.inbound.api.tasks import history_key
from starpulse.views.adapters.inbound.api.writing import model_body, whole
from starpulse.views.adapters.outbound import hook_posts

if TYPE_CHECKING:  # annotation only
    from starpulse.event_log.sessions.helpers import Helpers
    from starpulse.views.adapters.inbound.api.routing import Api
    from starpulse.views.ports.services import Services

logger = logging.getLogger(__name__)

_BOOL = TypeAdapter(bool)


def streams_asked(value: str) -> bool:
    """Whether the `stream` query value asks for the event stream."""
    try:
        return _BOOL.validate_python(value)
    except ValidationError:
        return False  # the list's query check refuses it


def rows(api: Api, task: str | None) -> list[dict[str, Any]]:
    """The sessions bound to `task` (by key or UUID), or to any open one, as the service holds them."""
    if api.services.sessions is None:
        return []
    return api.services.sessions(task and history_key(task, api.feed))


def named(api: Api, ids: Sequence[str], sessions: Sequence[str] = ()) -> list[dict[str, Any]]:
    """The sessions whose row's UUID is one of `ids`, or that their harness calls one of `sessions`, ended ones too."""
    if api.services.sessions is None:
        return []
    return api.services.sessions(None, ids=ids, sessions=sessions)


def _issued(request: Request) -> str:
    """The id the session the path names by its UUID is listed under; 404 for a UUID no session holds."""
    row = request.path_params["id"]
    if (session := session_tasks.issued(seams(request).feed.engine, row)) is None:
        raise NotHere(noun="session", ref=row).refused()
    return session


def report(request: Request) -> None:
    """Record what the session says of itself, answered once the event stream holds it."""
    body = model_body(request, SessionReportV1)
    publish = seams(request).services.report_session
    _or_refused(publish, _issued(request), body.event, body.at or datetime.now(UTC), body.blocked)


def report_usage(request: Request) -> None:
    """Keep the usage posted for an account as its meter's, which every account on that meter reads."""
    said = model_body(request, ReportedUsage)
    services = seams(request).services
    name = request.path_params["name"]
    if not (meters := services.accounts.meters(name) if services.accounts else {}):
        raise NotHere(noun="account", ref=name).refused()
    if said.rate_limits is None and said.pools is None:
        return
    # every meter's windows are judged before any is kept
    posted = {meter: _windows(said, services, harness) for meter, harness in meters.items()}
    for meter, windows in posted.items():
        _or_refused(services.keep_usage, meter, windows)


def _windows(said: ReportedUsage, services: Services, harness: str) -> dict[str, dict[str, float]]:
    """The windows and pools `said` of an account of `harness`, each with when it resets: a pool that says none takes the
    next reset of the harness's usage period, else is refused."""
    windows = said.rate_limits.model_dump(exclude_none=True) if said.rate_limits else {}
    for name, pool in (said.pools or {}).items():
        if pool.resetsOn:
            resets = pool.resetsOn.timestamp()
        else:
            config = services.harness_config()
            declared = config.harnesses.get(harness) if config else None
            if declared is None or (resets := declared.next_reset(time.time())) is None:
                raise Unprocessable(
                    error=f"pools.{name}.resetsOn is required, as {harness} has no monthly usage period"
                ).refused()
        windows[name] = {"used_percentage": pool.usedPercentage, "resets_at": resets}
    return windows


def collect(request: Request) -> tuple[SessionMessagesV1, Callable[[], None]]:
    """The messages waiting for the session, and the call that marks them delivered, for once the answer is sent."""
    messages, delivered = _or_refused(seams(request).services.collect_messages, _issued(request))
    return SessionMessagesV1.model_validate({"messages": messages}), delivered


def hook(request: Request) -> tuple[SessionHookAnswerV1, Callable[[], None]]:
    """Do what a harness's hook input asks: keep the inbox its headers post, name the calling session on a take about to
    run, note a Cursor tool call, as it starts and as it ends, as its task's activity, else report its turn or, for
    Cursor, its end. A Cursor tool call that ended is answered with the messages waiting for its session, and so is the
    end of its turn, which starts the next; they are marked delivered once that answer is sent. Every so many such calls
    are also asked for a line of text, so Cursor stops redrawing the ones before it. A take of a session its launch
    already named, by the header, keeps its input. A body that cannot be read is counted and answered empty, so a hook
    never fails the harness's turn."""
    if not (harness := query(request).get("harness", [""])[-1]):
        raise Unprocessable(error="harness names the harness's adapter").refused()
    try:
        payload = from_json(whole(request))
    except ValueError:
        payload = None
    if not isinstance(payload, dict) or not isinstance(event := payload.get("hook_event_name"), str):
        return _plain(_unreadable())
    if secret := request.headers.get(hook_rules.INBOX_TOKEN_HEADER):
        return _plain(_registered(request, payload, secret))  # this post records no turn: the harness's HTTP hook does
    if event in hook_rules.BEFORE_TOOL:
        if read := hook_rules.read_answer(payload):  # a read names its reader, whatever the launch named
            return _plain(SessionHookAnswerV1(read))
        # a take is answered and not noted: two hooks post it, and its one finish would leave a call open
        answer = hook_rules.take_answer(payload)
        if answer is not None or event != "preToolUse":  # Claude Code's own export records its calls
            launched = request.headers.get(hook_rules.SESSION_HEADER)
            return _plain(SessionHookAnswerV1((None if launched else answer) or {}))
    match event:
        case "Stop" | "stop":
            reported = hook_rules.turn_end(payload)
        case "UserPromptSubmit" | "beforeSubmitPrompt":
            reported = SessionReport.OPENED
        case "sessionEnd":  # Cursor's, on a session that quit; a killed one runs no hook
            reported = SessionReport.ENDED
        case "preToolUse" | "postToolUse" | "postToolUseFailure":  # Cursor's, which exports no record of the call
            reported = None
        case "PostModelSwitch":
            reported = None
        case _:
            return _plain()
    if not isinstance(session := payload.get("session_id"), str) or not session:
        return _plain(_unreadable())
    api = seams(request)
    if event == "PostModelSwitch":  # says nothing of a turn, only what the session runs on from here
        _note_pair(api, harness, session, hook_rules.switched_model(payload))
        return _plain()
    if harness == "cursor":
        _note_pair(api, harness, session, hook_rules.cursor_model(payload))
    ids = (request.headers.get(hook_rules.SESSION_HEADER) or "", session)
    if mark := next(filter(None, (_or_refused(api.services.switched, each) for each in ids)), None):
        # its task moved to another session: Claude Code's prompt is refused, and no turn of it says anything of the task
        refused = {"decision": "block", "reason": switched.refusal(mark)}
        return _plain(SessionHookAnswerV1(refused if event == "UserPromptSubmit" else {}))
    if event == "beforeSubmitPrompt" and isinstance(prompt := payload.get("prompt"), str) and api.services.note_prompt:
        # before the row check: a person may type in a session before it takes a task
        try:
            api.services.note_prompt(session, prompt, datetime.now(UTC).timestamp())
        except OSError as error:  # the session's report below is still published
            logger.warning("cannot keep a prompt of session %s: %s", session, error)
    if api.services.tool_calls and event == "sessionEnd":
        _or_refused(api.services.tool_calls.cleared, session)
    if helpers := api.services.helpers:
        _follow_helpers(helpers, harness, session, payload)
        if reported == SessionReport.SETTLED and _or_refused(helpers.running, session):
            reported = SessionReport.ACTIVE
    if harness == "cursor" and event == "beforeSubmitPrompt" and api.services.keep_turn_start:
        api.services.keep_turn_start(str(payload.get("generation_id") or ""))
    if reported is None:
        # a subagent posts under an id of its own, so its launch's names the task; a session on no task posts too
        if task := next(
            filter(None, (session_tasks.task_of(api.feed.engine, each) for each in ids[::-1] if each)), None
        ):
            _or_refused(api.services.note_activity, task, [_call(harness, session, event, payload)])
        if harness != "cursor" or event == "preToolUse":  # not a finished call of Cursor's
            return _plain()
        calls, read = api.services.tool_calls, event == "postToolUse"  # Cursor reads no answer to a failed call
        due = calls is not None and _or_refused(calls.line_due, session, read)
        if not read:
            return _plain()
        return _told(api.services, session, "additional_context", hook_rules.WRITE_A_LINE if due else "")
    if session_tasks.harness_bound(api.feed.engine, session) != harness:
        hook_posts.unrecorded("unknown_session")
        raise UnknownSession(session=session).refused()
    blocked = payload.get("stop_hook_active") is True
    if harness == "cursor" and event == "stop":
        _record_cursor_turn(api, session, payload)
    told = _plain()
    if (harness, event) == ("cursor", "stop") and hook_rules.takes_follow_up(payload):
        told = _told(api.services, session, "followup_message")
        if told[0].root:  # the next turn starts, so this one's end settles nothing
            reported = SessionReport.ACTIVE
    _or_refused(api.services.report_session, session, reported, datetime.now(UTC), blocked)
    return told


def _note_pair(api: Any, harness: str, session: str, pair: tuple[str | None, str | None]) -> None:
    """Keep a model or effort a hook saw `session` on; a write that fails is left unrecorded, as a hook never fails the
    harness's turn."""
    if pair == (None, None):
        return
    try:
        session_tasks.change_profile(api.feed.engine, harness, session, *pair, "operator_changed")
    except Exception:  # noqa: BLE001 - the turn goes on
        hook_posts.unrecorded("profile")


def _plain(answer: SessionHookAnswerV1 | None = None) -> tuple[SessionHookAnswerV1, Callable[[], None]]:
    """A hook's answer, empty by default, that carries no message, so sending it marks nothing."""
    return answer or SessionHookAnswerV1({}), lambda: None


def _told(services: Services, session: str, key: str, more: str = "") -> tuple[SessionHookAnswerV1, Callable[[], None]]:
    """The answer giving `session` what waits for it, then `more`, under `key`, the field its harness reads there. With
    the event stream away nothing waiting is given: the call was recorded, and what waits is asked for again at the
    next."""
    text, delivered = "", lambda: None
    if services.turn_messages is not None:
        try:
            text, delivered = services.turn_messages(session)
        except Unavailable as exc:
            logger.warning("session %s was told nothing that waits: %s", session, exc)
    said = "\n\n".join(filter(None, (text, more)))
    return (SessionHookAnswerV1({key: said}), delivered) if said else _plain()


def _record_cursor_turn(api: Any, session: str, payload: dict[str, Any]) -> None:
    """Add a Cursor turn's tokens to its task, once per `generation_id`. A write that fails is left unrecorded: a hook
    never fails the harness's turn."""
    turn = hook_rules.cursor_turn(payload)
    task = session_tasks.task_of(api.feed.engine, session)
    if turn is None or not task or api.services.record_spend is None:
        return
    at = datetime.now(UTC).timestamp()
    step = {"task": task, "at": at, "model": turn["model"], "effort": turn["effort"], **turn}
    try:
        api.services.record_spend(step, turn["generation"] or None, turn["generation"], task, at)
    except Exception:  # noqa: BLE001 - the turn still ends
        hook_posts.unrecorded("spend")


def _follow_helpers(helpers: Helpers, harness: str, session: str, payload: dict[str, Any]) -> None:
    """Keep the background helper a call launched, and forget a session's helpers once it quits."""
    if payload["hook_event_name"] == "sessionEnd":
        _or_refused(kept_helpers.cleared, helpers.state, session)
    elif helper := hook_rules.background_helper(payload):
        # the helper started when its call did, so what it wrote while the call ran is its own
        _or_refused(helpers.launched, harness, session, helper, datetime.now(UTC).timestamp() - _seconds(payload))


def _seconds(payload: dict[str, Any]) -> float:
    """The run time a finished call's hook input gives in `duration`, in ms; 0 when it gives none."""
    ran_ms = payload.get("duration")
    return max(ran_ms, 0) / 1000 if isinstance(ran_ms, int | float) else 0.0


def _call(harness: str, session: str, event: str, payload: dict[str, Any]) -> Signal:
    kind = "decision" if event == "preToolUse" else "tool"
    # a `duration` is on a finished call only: its run time is no silence
    return Signal(harness, session, kind, datetime.now(UTC).timestamp(), "", seconds=_seconds(payload))


def _registered(request: Request, payload: dict[str, Any], secret: str) -> SessionHookAnswerV1:
    session, socket = payload.get("session_id"), request.headers.get(hook_rules.INBOX_HEADER)
    if not isinstance(session, str) or not session or not socket:
        return _unreadable()
    register = seams(request).services.register_inbox
    cwd = str(payload.get("cwd") or "")
    turn_ended = payload.get("hook_event_name") == "Stop" and hook_rules.turn_end(payload) == SessionReport.SETTLED
    entrypoint = request.headers.get(hook_rules.ENTRYPOINT_HEADER) or ""
    config_dir = request.headers.get(hook_rules.CONFIG_DIR_HEADER)
    posted = Registration(session, socket, secret, cwd, turn_ended, entrypoint, config_dir)
    _or_refused(register, posted)
    return SessionHookAnswerV1({})


def _unreadable() -> SessionHookAnswerV1:
    hook_posts.unrecorded("unreadable")
    return SessionHookAnswerV1({})


def _or_refused[T](service: Callable[..., T] | None, *given: object) -> T:
    if service is None:
        raise SessionsUnavailable().refused()
    try:
        return service(*given)
    except Unavailable as exc:
        raise SessionsUnavailable().refused() from exc
