"""The models `grok models` prints, and the two flags a `(model, effort)` pair is passed as.

It prints one `- id` or `* id (default)` line per model, naming no effort; `default`, which is a choice of model, is none.
"""

import re
import subprocess

from starpulse.sessions.ports.harness import DetectedModel, ModelsUnreadError, why_unlisted

_LINE = re.compile(r"^\s*[-*] (?P<id>[a-z0-9][a-z0-9._-]*)(?: \(default\))?\s*$")
_EFFORT = re.compile(r"^(?P<model>grok-.+?)-(?P<effort>none|minimal|low|medium|high|xhigh|extra-high|max)$")


def listed(done: subprocess.CompletedProcess[str]) -> tuple[DetectedModel, ...]:
    """Each model the run `done` lists, in its order."""
    found = (line["id"] for line in map(_LINE.match, done.stdout.splitlines()) if line and line["id"] != "default")
    models = tuple(DetectedModel(model, model) for model in dict.fromkeys(found))
    if not models:
        raise ModelsUnreadError(f"grok listed no model: {why_unlisted(done)}")
    return models


def model_flags(pair: tuple[str, str | None] | None) -> list[str]:
    """The flags that run a `grok` command on a `(model, effort)`. A Grok id that ends in an effort, such as
    `grok-4.7-high`, is split into the two, a named effort winning over the id's; any other id is passed whole, as
    `gpt-5.1-codex-max` is a model's own name."""
    if not pair:
        return []
    model, effort = pair
    if split := _EFFORT.match(model):
        model, effort = split["model"], effort or ("xhigh" if split["effort"] == "extra-high" else split["effort"])
    return ["-m", model, *(["--effort", effort] if effort else [])]
