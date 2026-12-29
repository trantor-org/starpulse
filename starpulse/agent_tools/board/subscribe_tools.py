"""`board_subscribe` and `board_unsubscribe`: ask the bridge to add a subject to, or remove it from, the calling session's
JetStream consumer."""

import argparse
from collections.abc import Mapping
from contextlib import closing
from pathlib import Path
from typing import Any

from starpulse.agent_tools.client import api_client
from starpulse.agent_tools.client.api_client import CliError
from starpulse.bridge.following import inbox
from starpulse.bridge.following.requests import ask
from starpulse.bridge.publishing.publisher import Publisher, Unavailable
from starpulse.bridge.subjects.naming import stream_subjects, task_subject, token
from starpulse.bridge.subjects.subscriptions import covers, explicit_subject
from starpulse.runtime.config.file import bridge_settings, discover

# Only a caller that reads the whole config or a consumer pays for them; a registration does neither.
lazy from starpulse.bridge.following.consumers import Consumers
lazy from starpulse.runtime.config.loading import ConfigError, load

__all__ = ["register", "subscribed"]


def bridge(args: argparse.Namespace) -> Any:
    """The config's `[bridge]`, refused when the config is unreadable."""
    try:
        config = load(discover(args.config), adapters=False)
    except (ConfigError, OSError, ValueError) as exc:
        raise CliError("refused", f"config: {exc}") from exc
    return config.bridge


def _target(args: argparse.Namespace, environ: Mapping[str, str]) -> tuple[Any, str, list[str]]:
    config = bridge(args)
    session = args.session or environ.get("STARPULSE_SESSION", "")
    if not session:
        raise CliError("usage", "no session; pass `--session` or set `STARPULSE_SESSION`")
    try:
        subjects = [explicit_subject(config.board, subject) for subject in args.subject]
    except ValueError as exc:
        raise CliError("refused", str(exc)) from exc
    return config, token(session), subjects


def _register(args: argparse.Namespace, environ: Mapping[str, str]) -> bool:
    """Record the calling session's inbox; a session named that is not the caller's own is left alone."""
    own = environ.get("STARPULSE_SESSION", "")
    session = args.session or own
    if session != own:
        return False
    try:
        return inbox.register(session, environ, discover(args.config), bridge_settings)
    except ValueError as exc:
        raise CliError("refused", str(exc)) from exc


def _change(args: argparse.Namespace, environ: Mapping[str, str], add: bool) -> dict[str, Any]:
    """Ask the bridge to make the change, so it alone writes the consumer and no grant of its own races this one."""
    config, session, subjects = _target(args, environ)
    try:
        answer = ask(f"nats://127.0.0.1:{config.port}", config.board, session, subjects, add)
    except Unavailable as exc:
        raise CliError("unavailable", f"the bridge did not answer: {exc}") from exc
    except ValueError as exc:
        raise CliError("refused", str(exc)) from exc
    return {"session": session, "subject": subjects, "changed": answer["changed"], "subjects": answer["subjects"]}


def subscribe(args: argparse.Namespace, environ: Mapping[str, str]) -> dict[str, Any]:
    changed = _change(args, environ, add=True)
    _register(args, environ)
    return changed


def unsubscribe(args: argparse.Namespace, environ: Mapping[str, str]) -> dict[str, Any]:
    return _change(args, environ, add=False)


def register(args: argparse.Namespace, environ: Mapping[str, str]) -> dict[str, Any]:
    """Record the calling session's inbox with no subject, so its claim subscriptions reach it (a resumed session
    has a new socket and token); `registered` is false for a process the harness gave no inbox, or a session not its own."""
    session = args.session or environ.get("STARPULSE_SESSION", "")
    if not session:
        raise CliError("usage", "no session; pass `--session` or set `STARPULSE_SESSION`")
    return {"session": session, "registered": _register(args, environ)}


def subscribed(session: str, task: str, event: str, uuid: str, config: Path | None = None) -> bool:
    """Whether the consumer of `session`, or of the local session a claude.ai URL names, filters `event` of the task the
    key `task` names, on the subject the bridge publishes it on: under `uuid`, the `uuid` `board_task` reads (its
    `id` is the key), else the key. False when the bridge is off or unreachable."""
    try:
        settings = bridge(argparse.Namespace(config=config))
        stream = f"starpulse-{settings.board}"
        link = Publisher(f"nats://127.0.0.1:{settings.port}", stream, stream_subjects(settings.board))
        with closing(link):
            consumers = Consumers(link, stream)
            names = filter(None, {session, api_client.session_harness(config).local_id(session)})
            filters = [held for name in names for held in consumers.get(token(name)).filters]
    except CliError, Unavailable, OSError:
        return False
    subject = task_subject(settings.board, uuid or task, event)
    return bool(subject) and any(covers(held, subject) for held in filters)
