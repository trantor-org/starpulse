"""What a guard says about a move, and the models an adapter reports that a policy condition can name."""

from typing import Any

from pydantic import BaseModel, Field

from starpulse.contracts.values.record import Contract

__all__ = ["ADAPTER_MODELS", "Move", "RuleBreak", "Verdict"]

#: Each adapter to the models it reports, which a policy condition can name beside StarPulse's own.
ADAPTER_MODELS: dict[str, tuple[str, ...]] = {"github": ("pull_request",)}


class RuleBreak(Contract):
    """One board rule a move breaks: what it needs and the skill that produces it."""

    reason: str = Field(description="What the broken rule needs.")
    skill: str = Field(default="", description="The skill that produces what the rule needs; empty when none.")


def _known(model: type[BaseModel], raw: dict[str, Any]) -> dict[str, Any]:
    kept = {key: value for key, value in raw.items() if key in model.model_fields}
    return (
        {**kept, "warnings": [_known(RuleBreak, warning) for warning in kept["warnings"]]}
        if "warnings" in kept
        else kept
    )


class Verdict(Contract):
    """What a guard says to one actor about a move: allowed, or the reason and skill of the rule that refuses it."""

    allowed: bool = Field(
        description="False when a guard would refuse the move to this actor. Rules that ask about a pull request, another task, a link or the model and effort matrix are not checked, so true does not promise the write passes."
    )
    reason: str = Field(default="", description="What the refusing guard needs; empty when allowed.")
    skill: str = Field(default="", description="The skill that produces what the guard needs; empty when allowed.")
    warnings: tuple[RuleBreak, ...] = Field(
        default=(),
        description="The lane rules the move breaks that this actor is warned of and may still make, each with its skill.",
    )


class Move(Contract):
    """The verdict on moving a task to one column: allowed, or guarded by a declared rule."""

    allowed: bool = Field(
        description="False when a guard the board writer enforces would refuse the move. Rules that ask about a pull request, another task, a link or the model and effort matrix are not checked, so true does not promise the write passes."
    )
    reason: str = Field(
        default="",
        description="What the refusing guard needs; empty when the move is allowed, but for the archived move, which says how an agent requests it.",
    )
    skill: str = Field(default="", description="The skill that produces what the guard needs; empty when allowed.")
    writers: tuple[str, ...] = Field(
        default=(),
        description="The actors the machine YAML declares for the event behind the move; empty when it declares none, "
        "and then any actor may make it.",
    )
    actors: dict[str, Verdict] = Field(
        default_factory=dict,
        description="The verdict for an actor a guard treats apart from the rest, such as one it exempts or warns, by "
        "actor; any other actor meets the move's own.",
    )
    warnings: tuple[RuleBreak, ...] = Field(
        default=(), description="The lane rules the move breaks that the actor is warned of and may still make."
    )

    @classmethod
    def read(cls, raw: dict[str, Any]) -> Move:
        """A verdict from a server snapshot, dropping a field this client predates so a newer server never breaks it."""
        known = _known(cls, raw)
        actors = {actor: _known(Verdict, verdict) for actor, verdict in known.get("actors", {}).items()}
        return cls.model_validate({**known, "actors": actors})

    def permits(self, actor: str) -> bool:
        """False when the machine declares writers for the event and `actor` is none of them."""
        return not self.writers or actor in self.writers

    def for_actor(self, actor: str) -> Move:
        """The verdict as `actor` meets it: this move with the guard verdict kept for `actor`, or a refusal when `actor`
        is not among its writers."""
        move = self
        if (own := self.actors.get(actor)) is not None:
            move = self.model_copy(update=dict(own))
        if move.permits(actor):
            return move
        reason = move.reason or f"made by {', '.join(move.writers)}, not {actor}"
        return move.model_copy(update={"allowed": False, "reason": reason})
