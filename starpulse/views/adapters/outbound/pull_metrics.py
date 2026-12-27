"""How many pull requests are open in each repository the PR store holds, as a Prometheus metric."""

from starpulse.pulls.adapters.outbound.pulls import StoredPulls


def open_pulls_exposition(pulls: StoredPulls) -> str:
    """`starpulse_open_pulls` per repository: its OPEN records, 0 for a repository holding none."""
    return "\n".join(
        [
            "# HELP starpulse_open_pulls Open pull requests in the PR store, by repository.",
            "# TYPE starpulse_open_pulls gauge",
            *(f'starpulse_open_pulls{{repo="{repo}"}} {count}' for repo, count in sorted(pulls.open_counts().items())),
            "",
        ]
    )
