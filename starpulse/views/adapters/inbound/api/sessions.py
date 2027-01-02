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

from starpulse.contracts.api.dto.errors import NotHere, SessionsUnavailable, Unprocessable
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
    run, note a tool call of a harness that exports none as its task's activity, else report the session's prompt, turn
    end or exit. The harness is the one the post names, and `hook_rules.SHAPES` says what it posts and reads. Where it
    reads them, a finished tool call and a turn's end are answered with the messages waiting for the session, the latter
    starting the next turn; they are marked delivered once that answer is sent. A take of a session its launch already
    named, by the header, keeps its input. A body that cannot be read is counted and answered empty, so a hook never
    fails the harness's turn."""
    harness = query(request).get("harness", [""])[-1]
    if (shapes := hook_rules.SHAPES.get(harness)) is None:
        raise Unprocessable(error="harness names the harness's adapter").refused()
    try:
        payload = from_json(whole(request))
    except ValueError:
        payload = None
    if not isinstance(payload, dict) or not isinstance(event := payload.get("hook_event_name"), str):
        return _plain(_unreadable())
    if secret := request.headers.get(hook_rules.INBOX_TOKEN_HEADER):
        return _plain(_registered(request, payload, secret))  # this post records no turn: the harness's HTTP hook does
    moment = hook_rules.MOMENTS.get(event)
    if moment is hook_rules.Moment.BEFORE_TOOL:
        # a read names its reader, whatever the launch named
        if shapes.names_readers and (read := hook_rules.read_answer(payload)):
            return _plain(SessionHookAnswerV1(read))
        # a take is answered and not noted: two hooks post it, and its one finish would leave a call open
        answer = hook_rules.take_answer(payload, harness)
        if answer is not None or not shapes.notes_calls:
            launched = request.headers.get(hook_rules.SESSION_HEADER)
            return _plain(SessionHookAnswerV1((None if launched else answer) or {}))
    if moment not in shapes.moments:
        return _plain()
    if moment is hook_rules.Moment.TURN_END and not shapes.ends_turn(payload):
        return _plain()
    if not isinstance(session := payload.get("session_id"), str) or not session:
        return _plain(_unreadable())
    api = seams(request)
    if moment is hook_rules.Moment.MODEL_SWITCH:  # says nothing of a turn, only what the session runs on from here
        _note_pair(api, harness, session, hook_rules.switched_model(payload))
        return _plain()
    reported = _reported(moment, shapes, payload)
    helper = shapes.of_helper(payload)
    if helper and reported is not None:  # a helper's prompt and end say nothing of the session that launched it
        return _plain()
    _note_pair(api, harness, session, shapes.model(payload))
    ids = (request.headers.get(hook_rules.SESSION_HEADER) or "", session)
    if mark := next(filter(None, (_or_refused(api.services.switched, each) for each in ids)), None):
        # its task moved to another session: a prompt it can refuse is, and no turn of it says anything of the task
        refused = {"decision": "block", "reason": switched.refusal(mark)}
        refuses = shapes.refuses_prompts and moment is hook_rules.Moment.PROMPT
        return _plain(SessionHookAnswerV1(refused if refuses else {}))
    if moment is hook_rules.Moment.PROMPT and shapes.keeps_prompts:
        _keep_prompt(api, session, payload)  # before the row check: a person may type before the session takes a task
    if api.services.tool_calls and moment is hook_rules.Moment.SESSION_END:
        _or_refused(api.services.tool_calls.cleared, session)
    if helpers := api.services.helpers:
        _follow_helpers(helpers, harness, session, moment, shapes, payload)
        if reported == SessionReport.SETTLED and _or_refused(helpers.running, session):
            reported = SessionReport.ACTIVE
    counted = shapes.counts_turns
    if counted and moment is hook_rules.Moment.PROMPT and api.services.keep_turn_start:
        api.services.keep_turn_start(str(payload.get("generation_id") or ""))
    if reported is None:
        # a subagent posts under an id of its own, so its launch's names the task; a session on no task posts too
        if task := next(
            filter(None, (session_tasks.task_of(api.feed.engine, each) for each in ids[::-1] if each)), None
        ):
            _or_refused(api.services.note_activity, task, [_call(harness, session, moment, shapes, payload)])
        if moment is hook_rules.Moment.BEFORE_TOOL or shapes.after_tool is None or helper:
            return _plain()
        calls = api.services.tool_calls if shapes.asks_for_lines else None
        read = moment is hook_rules.Moment.AFTER_TOOL  # neither harness was seen to read an answer to a failed call
        due = calls is not None and _or_refused(calls.line_due, session, read)
        if not read:
            return _plain()
        return _told(api.services, session, shapes.after_tool, hook_rules.WRITE_A_LINE if due else "")
    if session_tasks.harness_bound(api.feed.engine, session) != harness:
        hook_posts.unrecorded("unknown_session")
        return _plain()  # accepted: a harness shows any refusal as a failed hook, and this session is no fault
    blocked = payload.get("stop_hook_active") is True
    told = _plain()
    if moment is hook_rules.Moment.TURN_END:
        if counted:
            _record_cursor_turn(api, session, payload)
        if shapes.at_turn_end is not None and shapes.follows_up(payload):
            told = _told(api.services, session, shapes.at_turn_end)
            if told[0].root:  # the next turn starts, so this one's end settles nothing
                reported = SessionReport.ACTIVE
    _or_refused(api.services.report_session, session, reported, datetime.now(UTC), blocked)
    return told


def _reported(moment: hook_rules.Moment, shapes: hook_rules.HookShapes, payload: dict[str, Any]) -> str | None:
    """What a post at `moment` reports of its session; None for one of a tool call, which reports nothing."""
    match moment:
        case hook_rules.Moment.TURN_END:
            return hook_rules.turn_end(payload, shapes.jobs)
        case hook_rules.Moment.PROMPT:
            return SessionReport.OPENED
        case hook_rules.Moment.SESSION_END:  # of a session that quit; a killed one runs no hook
            return SessionReport.ENDED
        case _:
            return None


def _keep_prompt(api: Any, session: str, payload: dict[str, Any]) -> None:
    """Keep the prompt a hook reports; one that cannot be written is logged, and the turn is still reported."""
    if not isinstance(prompt := payload.get("prompt"), str) or not api.services.note_prompt:
        return
    try:
        api.services.note_prompt(session, prompt, datetime.now(UTC).timestamp())
    except OSError as error:
        logger.warning("cannot keep a prompt of session %s: %s", session, error)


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


def _told(
    services: Services, session: str, answer: Callable[[str], dict[str, Any]], more: str = ""
) -> tuple[SessionHookAnswerV1, Callable[[], None]]:
    """The answer giving `session` what waits for it, then `more`, as `answer` shapes it for its harness. With the event
    stream away nothing waiting is given: the call was recorded, and what waits is asked for again at the next."""
    text, delivered = "", lambda: None
    if services.turn_messages is not None:
        try:
            text, delivered = services.turn_messages(session)
        except Unavailable as exc:
            logger.warning("session %s was told nothing that waits: %s", session, exc)
    said = "\n\n".join(filter(None, (text, more)))
    return (SessionHookAnswerV1(answer(said)), delivered) if said else _plain()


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


def _follow_helpers(
    helpers: Helpers,
    harness: str,
    session: str,
    moment: hook_rules.Moment,
    shapes: hook_rules.HookShapes,
    payload: dict[str, Any],
) -> None:
    """Keep the background helpers a post names, and forget a session's helpers once it quits."""
    if moment is hook_rules.Moment.SESSION_END:
        _or_refused(kept_helpers.cleared, helpers.state, session)
        return
    for helper, since in shapes.helpers(payload, datetime.now(UTC).timestamp()):
        _or_refused(helpers.launched, harness, session, helper, since)


def _call(
    harness: str, session: str, moment: hook_rules.Moment, shapes: hook_rules.HookShapes, payload: dict[str, Any]
) -> Signal:
    kind = "decision" if moment is hook_rules.Moment.BEFORE_TOOL else "tool"
    # a run time is on a finished call only, and is no silence
    ran_ms = payload.get(shapes.duration)
    seconds = max(ran_ms, 0) / 1000 if isinstance(ran_ms, int | float) else 0.0
    return Signal(harness, session, kind, datetime.now(UTC).timestamp(), "", seconds=seconds)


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
