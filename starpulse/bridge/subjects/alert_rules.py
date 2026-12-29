"""The alert subjects a declared rule publishes: the rules file is Grafana alerting provisioning (`groups[].rules[].title`),
and the bridge publishes `alert.<title as a subject token>.<event>`."""

from functools import lru_cache
from pathlib import Path

from starpulse.bridge.subjects.naming import token
from starpulse.yaml_load import load_yaml


@lru_cache(maxsize=1)
def _published(rules: Path, modified_ns: int) -> tuple[str, ...]:  # keyed on the mtime: an edited file is read again
    groups = load_yaml(rules.read_text(encoding="utf-8"))["groups"]
    return tuple(sorted({token(each["title"]) for group in groups for each in group["rules"]}))


def published(rules: Path) -> tuple[str, ...]:
    """The names the alert rules file `rules` publishes, as subject tokens."""
    rules = rules.resolve()  # two releases behind one link can hold files of one mtime
    return _published(rules, rules.stat().st_mtime_ns)
