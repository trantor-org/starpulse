"""The Claude Code adapter of the Harness port."""

from collections.abc import Mapping
from dataclasses import dataclass, field

from starpulse.contracts.sessions.harness import Harness
from starpulse.harness.model.harnesses import Tier


def model_flags(pair: tuple[str, str | None] | None) -> list[str]:
    """The flags that run a `claude` command on a `(model, effort)`; none for None."""
    model, effort = pair or (None, None)
    return [*(["--model", model] if model else []), *(["--effort", effort] if effort else [])]


@dataclass(frozen=True)
class ClaudeHarness:
    tiers: Mapping[str, Tier] = field(default_factory=dict)
    name: str = Harness.CLAUDE_CODE
    skills_dir: str = ".claude/skills"
    events: Mapping[str, str] = field(
        default_factory=lambda: {
            "SessionStart": "SESSION_STARTED",
            "UserPromptSubmit": "SESSION_STARTED",
            "Stop": "SESSION_STOPPED",
            "SessionEnd": "SESSION_ENDED",
            "user_prompt": "SESSION_STARTED",
            "skill_activated": "SKILL_USED",
            "assistant_response": "SESSION_STOPPED",
            "settled": "SESSION_SETTLED",
        }
    )

    def launch(self, task: str, verb: str, agent: tuple[str, str | None] | None, session: str) -> list[str]:
        return ["claude", *model_flags(agent), "--session-id", session, "--name", task, f"{verb} {task}"]

    def model(self, tier: str, effort: str | None) -> str:
        return self.tiers[tier].model_for(effort)
