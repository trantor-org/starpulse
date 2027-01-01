"""The per-task analytics: spend."""

from typing import Literal

from pydantic import Field

from starpulse.contracts.api._base import _Api


class SpendPhase(_Api):
    """One phase of one task: the tokens its steps burned, and the task's total against its cell's norm."""

    task: str = Field(description="The task's key, such as `PROJ-45`.")
    phase: Literal["setup", "discovery", "implement", "qa", "deliver", "review_fix"] = Field(
        description="`setup`, `discovery`, `implement`, `qa`, `deliver` or `review_fix`: `setup` is what was spent "
        "before the WORKTREE_READY of the task's `build` rows plus each session's opening step, `discovery` its `discovery` Stays, `qa`, `deliver` and `review_fix` "
        "the in-progress machine's, and `implement` the rest of the board machine's, with the fixes made after an "
        "`advised` qa round and before delivery's first gate, the main session's `qa` steps outside a review round "
        "(before a subagent launch, or from an edit until the next one) and the `qa` steps of a subagent that is no QA "
        "lens or judge; see `docs/sources.md`."
    )
    sessions: int | None = Field(
        default=None, description="On the `setup` row, the sessions bound to the task; null on every other row."
    )
    kind: str | None = Field(description="The task's `kind-*` label, without the prefix; null when it has none.")
    size: int | None = Field(description="The task's `size-*` label; null when it has none.")
    steps: int = Field(description="Model requests, a subagent's included.")
    input: int = Field(description="Tokens sent to the model that its cache did not hold.")
    output: int = Field(description="Tokens the model wrote.")
    cache_read: int = Field(description="Tokens sent to the model that it read from its cache.")
    cache_write: int = Field(description="Tokens sent to the model that it wrote to its cache.")
    wte: float = Field(
        description="Uncached input + output, cache reads and cache writes at their model's published price, 5 x output except 3 on Grok 4.7."
    )
    compactions: int = Field(description="The compactions that fell in the phase.")
    models: list[str] = Field(description="The ids of the models that made the phase's requests.")
    background_models: list[str] = Field(
        description="The `models` every request of which was a background call: one Claude Code makes beside the work, "
        "with no subagent behind it (a prompt suggestion, a session title). Still counted in `steps`, the tokens and `wte`."
    )
    task_wte: float = Field(description="`wte` summed over the task's phases.")
    overcounted: bool = Field(
        description="The task holds spend recorded before `[analytics] counted_once_since`, when a model call was stored "
        "once per machine tracking the task: its steps, tokens and `wte` read high."
    )
    norm_wte: float | None = Field(
        description="The sum of `phase_norm_wte` over the task's phases, null when any is null; for a task with no `qa` or `deliver` phase, the median whole-task `wte` of its cell."
    )
    above_norm: bool = Field(description="`task_wte` is over three times `norm_wte`.")
    phase_norm_wte: float | None = Field(
        description="The median `wte` of this phase over the tasks of the task's kind and size that ran it on the same "
        "model and effort, or of its kind and size when those have under five; null under five."
    )
    norm_profile: str | None = Field(
        description="The `<model>-<effort>` of the cell `phase_norm_wte` came from, or `mixed` for the kind and "
        "size cell pooling every one; null when there is no norm."
    )
    no_norm_reason: str | None = Field(
        description="Why `phase_norm_wte` is null: `no kind or size`, or `under 5 peers in kind × size`; "
        "null when there is a norm."
    )
    phase_above_norm: bool = Field(description="`wte` is over three times `phase_norm_wte`.")
