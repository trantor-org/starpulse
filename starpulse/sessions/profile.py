"""The model and effort a session is started on: the ones asked for, else the replaced session's, else the default of
its task's kind and size."""

from typing import NamedTuple

import _starpulse_sessions

from starpulse.event_log.sessions.tasks import Ran
from starpulse.harness.model.harnesses import Harnesses, concrete

__all__ = ["Default", "Launch", "differs", "launch_of", "mapped", "off_default"]


class Default(NamedTuple):
    """A task's default tier and effort, and whether a render approval lifted them."""

    model: str | None = None
    effort: str | None = None
    lifted: bool = False


class Launch(NamedTuple):
    #: The `--model` and `--effort` to start with; None passes neither.
    agent: tuple[str, str | None] | None
    #: The pair the session reports once it runs, which its row holds from the start.
    pair: tuple[str | None, str | None]
    #: Why the pair is not the task's plain default, when that is a reason of its own.
    reason: str | None


def launch_of(
    harnesses: Harnesses | None,
    harness: str,
    asked: tuple[str | None, str | None],
    previous: Ran | None,
    default: Default,
) -> Launch:
    """What a session of `harness` starts on. `asked` is a tier and effort this start names, and `previous` the session
    it replaces, None for one that replaces none. A replaced session's pair is taken as it is on its own harness, and
    through its tier and effort on another; one no tier runs there falls to the default."""
    tier, effort = asked
    agent, reason = None, None
    if harnesses and harness in harnesses.harnesses:
        if not tier and previous is not None:
            agent = mapped(harnesses, harness, previous.harness, previous.model, previous.effort, effort)
        # a start that names a tier alone keeps the replaced session's effort, where the tier offers it
        if agent is None and tier and not effort and previous and previous.harness in harnesses.harnesses:
            held = harnesses.harnesses[previous.harness].logical(previous.model, previous.effort)
            agent = harnesses.runs_on(harness, tier, held[1]) if held and held[1] else None
        if agent is None:
            agent = _runs(harnesses, harness, tier or default.model, effort or default.effort)
            reason = "render_approval" if default.lifted and not tier and agent else None
    return Launch(agent, concrete(*agent) if agent else (None, None), reason)


def mapped(
    harnesses: Harnesses | None, harness: str, ran_on: str, model: str, effort: str | None, named: str | None = None
) -> tuple[str, str | None] | None:
    """What runs on `harness` the pair `model` and `effort` of harness `ran_on`, at the effort `named` when given: the
    pair as it is on its own harness, through its tier and effort on another; None for one `harness` cannot run."""
    if not (harnesses and (known := harnesses.harnesses.get(harness))):
        return None
    if ran_on == harness:
        return known.launched(model, named or effort)
    if (was := harnesses.harnesses.get(ran_on)) and (held := was.logical(model, effort)):
        return _runs(harnesses, harness, held[0], named or held[1])
    return None


def differs(pair: tuple[str | None, str | None], other: tuple[str | None, str | None]) -> bool:
    """Whether two `(model, effort)` pairs name another model or effort; a field either does not know is no
    difference."""
    (model, effort), (other_model, other_effort) = pair, other
    moved = bool(model and other_model) and not _starpulse_sessions.same_model(model, other_model)
    return moved or bool(effort and other_effort and effort != other_effort)


def _runs(harnesses: Harnesses, harness: str, tier: str | None, effort: str | None) -> tuple[str, str | None] | None:
    """What `harness` runs `tier` at `effort` on, else the model of a tier that takes no effort."""
    return harnesses.runs_on(harness, tier, effort) or harnesses.runs_on(harness, tier, None)


def off_default(
    harnesses: Harnesses | None, harness: str, model: str | None, effort: str | None, default: Default
) -> bool:
    """Whether a session of `harness` on `model` and `effort` runs something other than `default` maps to there; False
    for a pair not known or a default the harness does not offer."""
    if not (harnesses and model and (runs := _runs(harnesses, harness, default.model, default.effort))):
        return False
    return differs((model, effort), concrete(*runs))
