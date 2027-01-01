"""The harness configuration: the model tiers a task names and what each tier runs on a harness.

An agent is named by tier and effort (`standard`, `high`), never by a harness's model id, so a page or a tracker stays
harness-agnostic. This file says, per harness, whether it can start a session, the model each tier runs on it and
which tiers take an effort. Callers that start a session resolve the two here; the server hands the page `as_json()`.
"""

import json
import tomllib
from calendar import monthrange
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

# lazy: an editable install finds these modules only with the checkout on the path, which `python -I` drops
lazy import _starpulse_harness
lazy import _starpulse_sessions

from starpulse.contracts.values.store_values import EffortLevel

__all__ = ["CannotStart", "Harness", "HarnessError", "Harnesses", "Tier", "concrete", "load_harnesses"]


def concrete(model: str, effort: str | None) -> tuple[str, str | None]:
    """The `(model, effort)` a session launched with them reports: a model id that ends in an effort, as a harness whose
    ids carry their own does, is split into the two."""
    stem, _, suffix = model.rpartition("-")
    return (stem, suffix) if stem and suffix in EffortLevel else (model, effort)


class HarnessError(ValueError):
    """The harness file is not one the view or a session start can run from."""


class CannotStart(HarnessError):
    """The harness the scheduler would be left on, `chosen`, starts no session."""

    def __init__(self, chosen: str) -> None:
        super().__init__(f"the selected harness must be one that can start sessions, not {chosen!r}")
        self.chosen = chosen


@dataclass(frozen=True)
class Tier:
    model: str
    efforts: tuple[str, ...]
    """The efforts this tier takes; empty when the harness gives it none."""
    models: dict[str, str] = field(default_factory=dict)
    """Optional per-effort model ids; when set, every effort must be named. Empty means use `model` for each."""
    run_efforts: dict[str, str] = field(default_factory=dict)
    """Optional per-effort session effort; when set, every effort must be named. Empty means run at the board effort."""

    @classmethod
    def of(cls, spec: dict[str, Any]) -> Tier:
        return cls(spec["model"], tuple(spec["efforts"]), spec["models"] or {}, spec["run_efforts"] or {})

    def model_for(self, effort: str | None) -> str:
        """The model this effort runs: `models[effort]` when present, else `model`."""
        return self.models[effort] if effort and effort in self.models else self.model

    def run_effort(self, effort: str | None) -> str | None:
        """The effort a session for this board effort runs at: `run_efforts[effort]` when present, else `effort`."""
        return self.run_efforts.get(effort, effort) if effort else effort

    def as_json(self) -> dict[str, Any]:
        body: dict[str, Any] = {"model": self.model, "efforts": list(self.efforts)}
        if self.models:
            body["models"] = dict(self.models)
        if self.run_efforts:
            body["run_efforts"] = dict(self.run_efforts)
        return body


@dataclass(frozen=True)
class Harness:
    name: str
    label: str
    sessions: bool
    """Whether a session can be started on this harness."""
    reason: str | None
    """Why it cannot, when `sessions` is false."""
    tiers: dict[str, Tier]
    usage_period: str | None = None
    """How its usage renews, a `UsagePeriod`; None declares no period."""
    reset_day: int | None = None
    """The day of the month a monthly period resets on; None for any other."""

    def next_reset(self, now: float) -> float | None:
        """When a monthly period next resets after the epoch `now`, at midnight UTC on `reset_day`, or on the last day of a
        month too short for it; None for a period with no set day."""
        if (day := self.reset_day) is None:
            return None

        def resets(year: int, month: int) -> datetime:
            return datetime(year, month, min(day, monthrange(year, month)[1]), tzinfo=UTC)

        today = datetime.fromtimestamp(now, UTC)
        reset = resets(today.year, today.month)
        if reset <= today:
            reset = resets(today.year + today.month // 12, today.month % 12 + 1)
        return reset.timestamp()

    def as_json(self) -> dict[str, Any]:
        body: dict[str, Any] = {
            "name": self.name,
            "label": self.label,
            "sessions": self.sessions,
            "reason": self.reason,
            "tiers": {name: tier.as_json() for name, tier in self.tiers.items()},
        }
        if self.usage_period:
            body["usage_period"] = self.usage_period
        if self.reset_day:
            body["reset_day"] = self.reset_day
        return body

    def agents(self) -> dict[tuple[str, str | None], tuple[str, str | None]]:
        """Each `(tier, effort)` this harness offers and the `(model, effort)` it runs it on."""
        return {
            (name, effort): (tier.model_for(effort), tier.run_effort(effort))
            for name, tier in self.tiers.items()
            for effort in tier.efforts or (None,)
        }

    def logical(self, model: str, effort: str | None) -> tuple[str, str | None] | None:
        """The `(tier, effort)` whose session a harness reports as `model` at `effort`, the one of that effort first;
        None for a pair no tier runs. An `effort` not known matches on the model alone."""
        found = [
            agent
            for agent, runs in self.agents().items()
            for run_model, run_effort in [concrete(*runs)]
            if _starpulse_sessions.same_model(run_model, model) and (effort is None or run_effort == effort)
        ]
        return next((agent for agent in found if agent[1] == effort), found[0] if found else None)

    def launched(self, model: str, effort: str | None) -> tuple[str, str | None]:
        """The `--model` and `--effort` that run a session on the reported pair `model` and `effort`."""
        runs = self.agents().values()
        if found := next((each for each in runs if concrete(*each) == (model, effort)), None):
            return found
        carried = any(concrete(*each)[0] != each[0] for each in runs)  # its model ids name their own effort
        return (f"{model}-{effort}" if carried and effort else model), effort


@dataclass(frozen=True)
class Harnesses:
    tiers: tuple[str, ...]
    harnesses: dict[str, Harness]

    @classmethod
    def parse(cls, raw: dict[str, Any]) -> Harnesses:
        """The harnesses a config in the harness file's shape declares, or a `HarnessError` naming what is wrong."""
        try:
            # a TOML date crosses as its text, which the rule judges like any other value
            config = json.loads(_starpulse_harness.parse(json.dumps(raw, default=str)))
        except ValueError as exc:
            raise HarnessError(str(exc)) from None
        harnesses = {
            row["harness"]: Harness(
                row["harness"],
                row["label"],
                row["sessions"],
                row["reason"],
                {name: Tier.of(spec) for name, spec in row["tiers"].items()},
                row["usage_period"],
                row["reset_day"],
            )
            for row in config["harnesses"]
        }
        return cls(tuple(config["tiers"]), harnesses)

    def offered(self) -> frozenset[tuple[str, str | None]]:
        """Every `(tier, effort)` some harness offers."""
        return frozenset(agent for each in self.harnesses.values() for agent in each.agents())

    def runs_on(self, harness: str, model: str | None, effort: str | None) -> tuple[str, str | None] | None:
        """The `(model, effort)` `harness` runs the tier `model` at `effort` on; None where it does not offer them."""
        known = self.harnesses.get(harness)
        return known.agents().get((model or "", effort or None)) if known else None

    def can_start(self, name: str) -> bool:
        """Whether a session can start on the harness `name`."""
        return getattr(self.harnesses.get(name), "sessions", False)

    def as_json(self) -> dict[str, Any]:
        """What the page reads: the tiers in order and each harness with its models and efforts."""
        return {"tiers": list(self.tiers), "harnesses": [h.as_json() for h in self.harnesses.values()]}

    def as_toml(self) -> dict[str, Any]:
        """The config as the harness file holds it, which `parse` reads back."""
        body = self.as_json()
        return {
            "tiers": body["tiers"],
            "harnesses": {h.pop("name"): h for h in body["harnesses"]},
        }


def load_harnesses(path: Path) -> Harnesses:
    """The harnesses `path` declares, or a `HarnessError` naming what is wrong."""
    return Harnesses.parse(tomllib.loads(path.read_text()))
