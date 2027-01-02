"""The owner's validation profile: the rules one file sets for a task's fields, each a template StarPulse defines with
the owner's parameters. A template's version never changes what it accepts: another behavior is another version."""

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, ValidationError, field_validator

from starpulse.board.model.validation_profile.markdown import asks_for_structure, markdown_faults

__all__ = ["ProfileRefused", "Rules", "faults", "parse_profile", "read_profile_file"]

#: Each field's rules in the form StarPulse keeps them, which `parse_profile` also reads back as `fields`.
Rules = dict[str, list[dict[str, Any]]]
#: The most rules one field takes.
_MOST_RULES = 10


class ProfileRefused(ValueError):
    """A profile StarPulse does not take, saying where and why."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class _EnumParams(_Strict):
    values: list[Annotated[str, Field(min_length=1)]] = Field(min_length=1)

    @field_validator("values")
    @classmethod
    def _once(cls, values: list[str]) -> list[str]:
        if len(set(values)) != len(values):
            raise ValueError("a value is listed twice")
        return values


def _structured(template: str) -> str:
    if not asks_for_structure(template):
        raise ValueError("the template holds no heading and no block")
    return template


class _MarkdownParams(_Strict):
    template: Annotated[str, AfterValidator(_structured)]


def _enum_faults(params: _EnumParams, value: str) -> list[str]:
    return [] if value in params.values else [f"{value} is not one of: {', '.join(params.values)}"]


@dataclass(frozen=True)
class _Template:
    params: type[_Strict]
    fields: frozenset[str]
    """The task fields a rule of this template may check."""
    faults: Callable[[Any, str], list[str]]


_TEMPLATES = {
    ("ENUM", 1): _Template(_EnumParams, frozenset({"kind", "type"}), _enum_faults),
    ("MARKDOWN", 1): _Template(
        _MarkdownParams, frozenset({"description"}), lambda params, value: markdown_faults(params.template, value)
    ),
}
_FIELDS = frozenset().union(*(template.fields for template in _TEMPLATES.values()))


class _Rule(_Strict):
    template: str
    templateVersion: int = Field(default=1, strict=True)
    params: dict[str, Any]
    severity: Literal["REJECT", "WARN"]
    message: str | None = None


class _Profile(_Strict):
    formatVersion: int = Field(ge=1, le=1, strict=True)
    fields: dict[str, Any]


def _validated[M: BaseModel](model: type[M], raw: object, at: str = "") -> M:
    try:
        return model.model_validate(raw)
    except ValidationError as exc:
        error = exc.errors()[0]
        where = ".".join(str(part) for part in error["loc"])
        why = "unknown parameter" if error["type"] == "extra_forbidden" else error["msg"]
        raise ProfileRefused(f"{at}{where}: {why}" if where else f"{at}{why}") from exc


def _rule(field: str, at: str, raw: object) -> dict[str, Any]:
    if field not in _FIELDS:
        raise ProfileRefused(f"{at}: unknown field; a rule checks one of {', '.join(sorted(_FIELDS))}")
    rule = _validated(_Rule, raw, f"{at}: ")
    if (template := _TEMPLATES.get((rule.template, rule.templateVersion))) is None:
        if any(name == rule.template for name, _ in _TEMPLATES):
            raise ProfileRefused(f"{at}: unknown version {rule.templateVersion} of template {rule.template}")
        raise ProfileRefused(f"{at}: unknown template {rule.template}")
    if field not in template.fields:
        raise ProfileRefused(f"{at}: template {rule.template} does not apply to {field}")
    params = _validated(template.params, rule.params, f"{at}: params.")
    return {**rule.model_dump(), "params": params.model_dump()}


def parse_profile(raw: object) -> Rules:
    """The rules of the profile `raw`, each naming its template version; `ProfileRefused` for any part off the format."""
    rules: Rules = {}
    for field, entry in _validated(_Profile, raw).fields.items():
        listed = entry if isinstance(entry, list) else [entry]
        if not 1 <= len(listed) <= _MOST_RULES:
            raise ProfileRefused(f"{field}: one rule or a list of 1 to {_MOST_RULES}, not {len(listed)}")
        rules[field] = [_rule(field, f"{field}[{at}]", rule) for at, rule in enumerate(listed)]
    return rules


def _named_once(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    named: dict[str, Any] = {}
    for name, value in pairs:
        if name in named:  # JSON keeps the last of two, so a rule would be dropped in silence
            raise ProfileRefused(f"{name} is named twice")
        named[name] = value
    return named


def read_profile_file(file: Path) -> Rules:
    """The rules of the JSON profile in `file`; `ProfileRefused` for a file that cannot be read or holds none."""
    try:
        raw = json.loads(file.read_text(encoding="utf-8"), object_pairs_hook=_named_once)
    except ProfileRefused:
        raise
    except (OSError, UnicodeDecodeError) as exc:
        raise ProfileRefused(f"cannot be read: {exc}") from exc
    except (ValueError, RecursionError) as exc:  # also too many digits for an int, and too deep to parse
        raise ProfileRefused(f"not JSON: {exc}") from exc
    return parse_profile(raw)


def faults(rule: Mapping[str, Any], value: str) -> list[str]:
    """What `rule`, one of `Rules`, finds wrong with `value`; none for a value it takes."""
    template = _TEMPLATES[rule["template"], rule.get("templateVersion", 1)]
    return template.faults(template.params.model_validate(rule["params"]), value)
