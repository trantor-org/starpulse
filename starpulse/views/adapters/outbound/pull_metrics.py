"""How many pull requests are open in each repository the PR store holds, as a Prometheus metric."""

from collections.abc import Callable, Mapping


def open_pulls_exposition(open_counts: Callable[[], Mapping[str, int]]) -> str:
    """`starpulse_open_pulls` per repository, as `open_counts` answers: its OPEN records, 0 for one holding none."""
    return "\n".join(
        [
            "# HELP starpulse_open_pulls Open pull requests in the PR store, by repository.",
            "# TYPE starpulse_open_pulls gauge",
            *(f'starpulse_open_pulls{{repo="{repo}"}} {count}' for repo, count in sorted(open_counts().items())),
            "",
        ]
    )
