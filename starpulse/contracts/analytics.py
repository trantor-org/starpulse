"""The `[analytics]` config table: what the instance's agents' telemetry is read against.

StarPulse reads session and per-task analytics from the harness exports, and the vocabulary those reads need belongs
to the instance, not the package:

- `roots`: absolute checkout paths. A path a tool call read or wrote is cut to an area (its first two components) below
  the root it is under; a `*` matches one path component, so `/repo/.claude/worktrees/*` is every worktree of `/repo`.
  A path under no root is no area, and with no root there are no areas.
What a session's own events say about its work is read against more keys, so the package names no instance's
tasks or skills:

- `injected_openings`: prefixes of a prompt's text. A prompt that opens with one is labelled `injected` (a harness
  or scheduler wrote it), any other `human`; the label is stored and the text never is.
- `[analytics.session_origins]`: per origin name, the prompt prefixes that open a session it names (a start service's
  start prompt, a phase or wake `/clear`'s skill line). A session's `origin` is labelled with the
  first prompt's match, `operator` for any other `human` prompt and `injected` for an injected one (an injected
  prompt stays `injected` even when it matches an origin).
- `[analytics.labeller]`: the typed-decision endpoint (`url`, the checkpoint `model`, optional `instructions` and a
  `timeout` in seconds, 2 by default) that names a `human` Claude Code prompt's intent, one of the `criteria` table's
  labels (label to definition) or `unsure`. The prompt's text is sent to it and only the label is kept; an endpoint that
  is unreachable, slow or answers nothing usable leaves the label empty. With none, no prompt is labelled.
- `operator_tools`: tools whose result is an operator's answer, such as `AskUserQuestion` and `ExitPlanMode`. The
  answer arrives as a tool result, not a prompt, so the silence before it is the operator's wait, not the agent's.
- `claims`: regular expressions a transcript read runs over each shell command and each `Skill` call's arguments
  (live telemetry takes a session's task from the session map). Group 1 is a task key; a match under the board's
  key scheme says the session now works that task, and every step after it is the task's until another claim. A key
  that differs from the board's only by case names the board's spelling.
- `completion_skill` and `completion_call`: a task is complete in a session that loaded the skill and ran a shell
  command matching the call.
- `command_runner` and `commands`: what a tool call's seconds are labelled by (`starpulse_command_seconds`).
  A shell command is named by the program it runs, or for `command_runner`, the instance's command-line tool, by its
  first operand; a `command_run` call is named by its `name`. A call of a tool `[project.tools]` declares is labelled by the tool's
  name; any other call that ran no name in `commands` is labelled by its tool.

More keys name the instance's vocabulary for reading its sessions and scoring its tasks:

- `eval_attribute`: the OTLP attribute (on a resource or a record) that stamps an eval run's purpose; none: no run is
  an eval.
- `ladder`: the profiles a task is tried on, cheapest first, each `<model family>-<effort>` (`sonnet-low`). A mid-session
  move up it is a raise, down it a lowering; a profile off it moves nothing, and with none declared no move counts.
- `phases`: the lifecycle skills a task session loads, in order; a session's `role` is the furthest of them it loaded
  (`other` when none, and for every session when none is declared).
- `weights`: a table of each task score part to its weight; no verb reads it now, and
  the key stays so a config that sets it loads.
- `size_bands`: a table of each task size (`"5"`) to the `[steps, active minutes]` a task of that size lands within (its
  p90); no verb reads it now that `analytics estimates` is gone, and the key stays so a config that sets it loads.
- `default_repo`: an `owner/name` no verb reads now; the key stays so a config that sets it loads.
- `counted_once_since`: an ISO 8601 date-time with its offset, as text, when this instance began storing a model call once per task rather
  than once per machine tracking it; a task with spend from before then is marked `overcounted`. None: no task is.
- `size_goal_wte`: a table of each task size (`"5"`) to the weighted tokens a task of that size should stay at or under, a
  fixed amount the operator sets, never derived from spend. Each is exported as `starpulse_size_goal_wte{size}`, and a
  settled task's WTE over its size's goal is observed in `starpulse_slice_goal_ratio`. None: no size has a goal.
- `outlier_ratio`: how many times its norm a settled task's spend must reach to appear in the per-task outlier
  series (`starpulse_slice_task_*`); 3 by default.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime

__all__ = ["Analytics", "AnalyticsError", "Labeller", "parse_analytics"]

_KEYS = {
    "roots",
    "injected_openings",
    "session_origins",
    "operator_tools",
    "claims",
    "completion_skill",
    "completion_call",
    "command_runner",
    "commands",
    "labeller",
    "eval_attribute",
    "ladder",
    "phases",
    "weights",
    "size_bands",
    "default_repo",
    "counted_once_since",
    "size_goal_wte",
    "outlier_ratio",
}
_LABELLER_KEYS = {"url", "model", "instructions", "criteria", "timeout"}


class AnalyticsError(ValueError):
    """The table cannot be read; the message names the key to fix."""


@dataclass(frozen=True)
class Labeller:
    """The endpoint that names a human prompt's intent: a typed-decision `url` asked one `choice` question over the
    `criteria` (label to definition) of the checkpoint `model`, given `timeout` seconds to answer."""

    url: str
    model: str
    criteria: dict[str, str]
    instructions: str = ""
    timeout: float = 2.0


@dataclass(frozen=True)
class Analytics:
    roots: tuple[str, ...] = ()
    """The checkouts a path is cut to an area under; none: no areas."""
    injected_openings: tuple[str, ...] = ()
    """Prefixes that label a prompt `injected`; none: every prompt is `human`."""
    session_origins: tuple[tuple[str, tuple[str, ...]], ...] = ()
    """Per origin name, the prefixes of the prompt that opens a session it names; a prompt matching none is `operator`."""
    operator_tools: frozenset[str] = frozenset()
    """Tools whose result is an operator's answer; the silence before one is the operator's wait. None: no tool waits."""
    claims: tuple[re.Pattern[str], ...] = ()
    """Patterns whose group 1 is the task a shell command or a `Skill` call's arguments claims; none: no claims."""
    completion_skill: str = ""
    """The skill whose load, with a `completion_call`, marks a session's task complete."""
    completion_call: re.Pattern[str] | None = None
    """The shell command that, after `completion_skill` loaded, marks the task complete."""
    command_runner: str = ""
    """The shell command whose first operand names the command a tool call ran; none: no shell call names one."""
    commands: frozenset[str] = frozenset()
    """The command names a tool call's seconds are labelled by; any other call, and every call when none, is labelled by
    its tool, an MCP tool by its server, unless it is one of `tools`."""
    tools: frozenset[str] = frozenset()
    """The tools `[project.tools]` declares, whose own calls are labelled by their name; no `[analytics]` key sets it."""
    labeller: Labeller | None = None
    """The endpoint that labels a human prompt's intent at ingest; none: no prompt carries a label."""
    eval_attribute: str = ""
    """The OTLP attribute that stamps an eval run's purpose; none: no signal is an eval."""
    ladder: tuple[str, ...] = ()
    """The `<family>-<effort>` profiles cheapest first; none: no profile move is a raise or a lowering."""
    phases: tuple[str, ...] = ()
    """The lifecycle skills in order; a session's role is the furthest loaded, `other` when none."""
    weights: tuple[tuple[str, float], ...] = ()
    """Each task score part's weight over the built-in one, as `(part, weight)` pairs."""
    size_bands: tuple[tuple[int, int, float], ...] = ()
    """Each size's p90 steps and active minutes, as `(size, steps, minutes)` smallest size first; none: effort is
    not measured against a size."""
    default_repo: str = ""
    """The `owner/name` no verb reads now; none: the key stays so a config that sets it loads."""
    counted_once_since: float | None = None
    """The epoch time a model call began to be stored once per task; none: no spend is marked over-counted."""
    size_goal_wte: tuple[tuple[int, float], ...] = ()
    """Each size's goal in weighted tokens, as `(size, goal)` pairs smallest size first; none: no size has a goal."""
    outlier_ratio: float = 3.0
    """The multiple of its norm at which a settled task is an outlier."""


def _texts(raw: Mapping[str, object], key: str) -> tuple[str, ...]:
    value = raw.get(key, [])
    if not isinstance(value, list) or not all(isinstance(item, str) and item for item in value):
        raise AnalyticsError(f"analytics: {key} must be a list of text")
    return tuple(value)


def _origins(raw: object) -> tuple[tuple[str, tuple[str, ...]], ...]:
    if not isinstance(raw, dict):
        raise AnalyticsError("analytics: session_origins must map each origin name to a list of prompt prefixes")
    return tuple((str(name), _texts({name: openings}, name)) for name, openings in raw.items())


def _text(raw: Mapping[str, object], key: str) -> str:
    value = raw.get(key, "")
    if not isinstance(value, str):
        raise AnalyticsError(f"analytics: {key} must be text")
    return value


def _since(raw: object) -> float | None:
    if raw is None:
        return None
    try:
        since = datetime.fromisoformat(raw) if isinstance(raw, str) else None
    except ValueError:
        since = None
    if since is None or since.tzinfo is None:
        raise AnalyticsError(
            'analytics: counted_once_since must be a date-time with its offset, as "2026-01-31T12:00:00Z"'
        )
    return since.timestamp()


def _weights(raw: object) -> tuple[tuple[str, float], ...]:
    if not isinstance(raw, dict) or not all(
        isinstance(v, int | float) and not isinstance(v, bool) and v >= 0 for v in raw.values()
    ):
        raise AnalyticsError("analytics: weights must map each score part to a weight of 0 or more")
    return tuple(sorted((str(part), float(weight)) for part, weight in raw.items()))


def _size_bands(raw: object) -> tuple[tuple[int, int, float], ...]:
    message = "analytics: size_bands must map each size to [steps, active minutes] of 0 or more"
    if not isinstance(raw, dict):
        raise AnalyticsError(message)
    bands = []
    for size, band in raw.items():
        numbers = isinstance(band, list) and len(band) == 2 and all(isinstance(n, int | float) and n >= 0 for n in band)
        if not (str(size).isdigit() and numbers):
            raise AnalyticsError(message)
        bands.append((int(size), int(band[0]), float(band[1])))
    return tuple(sorted(bands))


def _size_goals(raw: object) -> tuple[tuple[int, float], ...]:
    message = "analytics: size_goal_wte must map each size to a goal in weighted tokens above 0"
    if not isinstance(raw, dict):
        raise AnalyticsError(message)
    goals = []
    for size, goal in raw.items():
        if not (str(size).isdigit() and isinstance(goal, int | float) and not isinstance(goal, bool) and goal > 0):
            raise AnalyticsError(message)
        goals.append((int(size), float(goal)))
    return tuple(sorted(goals))


def _ratio(raw: object) -> float:
    if isinstance(raw, bool) or not isinstance(raw, int | float) or raw <= 0:
        raise AnalyticsError("analytics: outlier_ratio must be a number of times the norm above 0")
    return float(raw)


def _table(raw: object, who: str, known: set[str], name: str) -> dict[str, object]:
    if not isinstance(raw, dict):
        raise AnalyticsError(f"{who} must be a {name} table")
    if unknown := sorted(raw.keys() - known):
        raise AnalyticsError(f"{who}: unknown key(s) {', '.join(unknown)}; known: {', '.join(sorted(known))}")
    return raw


def _labeller(raw: object) -> Labeller:
    who = "analytics.labeller"
    table = _table(raw, who, _LABELLER_KEYS, "[analytics.labeller]")
    for key in ("url", "model"):
        if not isinstance(table.get(key), str) or not table[key]:
            raise AnalyticsError(f"{who} needs {key}")
    criteria = table.get("criteria")
    if not criteria:
        raise AnalyticsError(f"{who}: needs criteria")
    if not isinstance(criteria, dict) or not all(isinstance(v, str) and v for v in criteria.values()):
        raise AnalyticsError(f"{who}: criteria must map each label to its definition")
    instructions = table.get("instructions", "")
    if not isinstance(instructions, str):
        raise AnalyticsError(f"{who}: instructions must be text")
    timeout = table.get("timeout", Labeller.timeout)
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0:
        raise AnalyticsError(f"{who}: timeout must be a positive number of seconds")
    return Labeller(str(table["url"]), str(table["model"]), dict(criteria), instructions, float(timeout))


def _pattern(value: object, who: str) -> re.Pattern[str]:
    if not isinstance(value, str) or not value:
        raise AnalyticsError(f"analytics: {who} must be a regular expression")
    try:
        return re.compile(value)
    except re.error as exc:
        raise AnalyticsError(f"analytics: {who} is not a regular expression: {exc}") from exc


def _claims(raw: Mapping[str, object]) -> tuple[re.Pattern[str], ...]:
    found = raw.get("claims", [])
    if not isinstance(found, list):
        raise AnalyticsError("analytics: claims must be a list of text")
    patterns = tuple(_pattern(value, f"claims[{at}]") for at, value in enumerate(found))
    for at, pattern in enumerate(patterns):
        if pattern.groups < 1:
            raise AnalyticsError(f"analytics: claims[{at}] needs a group that captures the task key")
    return patterns


def parse_analytics(raw: object) -> Analytics:
    """The `[analytics]` table, or the empty one for `None`; each refusal names the key to fix."""
    if raw is None:
        return Analytics()
    if not isinstance(raw, dict):
        raise AnalyticsError("analytics must be an [analytics] table")
    if unknown := sorted(raw.keys() - _KEYS):
        raise AnalyticsError(f"analytics: unknown key(s) {', '.join(unknown)}; known: {', '.join(sorted(_KEYS))}")
    roots = _texts(raw, "roots")
    if not all(root.startswith("/") for root in roots):
        raise AnalyticsError("analytics: roots must be absolute paths")
    skill = raw.get("completion_skill", "")
    if not isinstance(skill, str):
        raise AnalyticsError("analytics: completion_skill must be text")
    call = raw.get("completion_call")
    return Analytics(
        eval_attribute=_text(raw, "eval_attribute"),
        ladder=_texts(raw, "ladder"),
        phases=_texts(raw, "phases"),
        weights=_weights(raw.get("weights", {})),
        size_bands=_size_bands(raw.get("size_bands", {})),
        default_repo=_text(raw, "default_repo"),
        counted_once_since=_since(raw.get("counted_once_since")),
        size_goal_wte=_size_goals(raw.get("size_goal_wte", {})),
        outlier_ratio=_ratio(raw.get("outlier_ratio", Analytics.outlier_ratio)),
        roots=roots,
        injected_openings=_texts(raw, "injected_openings"),
        session_origins=_origins(raw.get("session_origins", {})),
        operator_tools=frozenset(_texts(raw, "operator_tools")),
        claims=_claims(raw),
        completion_skill=skill,
        command_runner=_text(raw, "command_runner"),
        commands=frozenset(_texts(raw, "commands")),
        completion_call=None if call is None else _pattern(call, "completion_call"),
        labeller=None if (labeller := raw.get("labeller")) is None else _labeller(labeller),
    )
