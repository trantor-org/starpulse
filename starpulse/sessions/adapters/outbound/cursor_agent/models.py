"""The models `cursor-agent --list-models` prints, each once.

It prints one `id - Name` line per model, effort and speed. The efforts of one model fold into it, keyed by the effort in
the id; a Fast or Thinking version stays a model of its own, and `auto`, which is a choice of model, is none. A
model's own name may end in `max`, as `gpt-5.1-codex-max` does: it is one where another id adds an effort to it.
"""

import re
import subprocess

from starpulse.sessions.ports.harness import DetectedModel, ModelsUnreadError, why_unlisted

_LINE = re.compile(r"^(?P<id>[a-z0-9][a-z0-9._-]*) - (?P<name>.+)$")
_VERSION = re.compile(
    r"^(?P<stem>.+?)-(?P<effort>none|minimal|low|medium|high|xhigh|extra-high|max)(?P<kind>(?:-thinking)?(?:-fast)?)$"
)
#: The word a name carries for each effort; a name may leave out its model's usual one.
_WORDS = {
    "none": "None",
    "minimal": "Minimal",
    "low": "Low",
    "medium": "Medium",
    "high": "High",
    "xhigh": "Extra High",
    "max": "Max",
}
#: Cursor ends some names with zero-width characters.
_UNSEEN = re.compile("[\u200b-\u200d\u2060\ufeff]")


def _named(name: str, effort: str) -> str:
    """`name` without the last word for `effort`: an earlier one is part of the model's name."""
    return " ".join(re.sub(rf"(.*)\b{_WORDS[effort]}\b", r"\1", name).split()) if effort else name


def listed(done: subprocess.CompletedProcess[str]) -> tuple[DetectedModel, ...]:
    """Each model the run `done` lists, in its order."""
    names: dict[str, str] = {}
    ids: dict[str, dict[str, str]] = {}  # each model's id by effort, "" for the id that names none
    lines = (_LINE.match(_UNSEEN.sub("", line).strip()) for line in done.stdout.splitlines())
    found_lines = [found for found in lines if found and found["id"] != "auto"]
    stems = {version["stem"] for found in found_lines if (version := _VERSION.match(found["id"]))}
    for found in found_lines:
        model, effort, key = found["id"], "", found["id"]
        if (version := _VERSION.match(model)) and f"{version['stem']}-{version['effort']}" not in stems:
            effort = "xhigh" if version["effort"] == "extra-high" else version["effort"]
            key = version["stem"] + version["kind"]
        names.setdefault(key, _named(found["name"], effort))
        ids.setdefault(key, {})[effort] = model
    if not names:
        raise ModelsUnreadError(f"cursor-agent listed no model: {why_unlisted(done)}")
    return tuple(_model(names[key], ids[key]) for key in names)


def _model(name: str, by_effort: dict[str, str]) -> DetectedModel:
    """The model whose ids are `by_effort`; an id that names no effort is its medium, unless another id is."""
    bare = by_effort.pop("", None)
    if not by_effort:
        return DetectedModel(name, bare or "")
    if bare:
        by_effort.setdefault("medium", bare)
    default = bare or by_effort.get("medium") or by_effort.get("high") or next(iter(by_effort.values()))
    return DetectedModel(name, default, by_effort)
