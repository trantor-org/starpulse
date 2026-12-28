"""The alert subjects a declared rule publishes: the rules file is Grafana alerting provisioning (`groups[].rules[].title`),
and the bridge publishes `alert.<title as a subject token>.<event>`."""

from functools import lru_cache
from pathlib import Path

from starpulse.bridge.subjects.naming import token
from starpulse.event_log.tasks.incident_scope import wait_key
from starpulse.yaml_load import load_yaml


@lru_cache(maxsize=1)
def _published(rules: Path, modified_ns: int) -> tuple[str, ...]:  # keyed on the mtime: an edited file is read again
    groups = load_yaml(rules.read_text(encoding="utf-8"))["groups"]
    return tuple(sorted({token(each["title"]) for group in groups for each in group["rules"]}))


def unpublished(rules: Path, subject: str) -> str | None:
    """Why a wait on the readable `subject` can never release, when it names an alert rule `rules` does not publish."""
    prefix, entity, rule, event = subject.rsplit(".", 3)
    if entity != "alert":
        return None
    names = _published(rules, rules.stat().st_mtime_ns)
    if rule in names:
        return None
    refusal = f"no alert rule publishes {rule!r}"
    if near := next((name for name in names if wait_key(f"{prefix}.alert.{name}.{event}") == wait_key(subject)), None):
        return f"{refusal}; the rule publishes {prefix}.alert.{near}.{event}"
    return f"{refusal}, so {subject} never fires"
