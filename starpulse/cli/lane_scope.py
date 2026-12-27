"""Scopes the harness's own tools to the lane a session holds: the worktree's local Claude Code settings deny every
native tool the lane does not allow, and the harness applies an edit on the session's next turn.

A worktree on the agents' machine is read and written through its account's multiplexer adapter, by one command each."""

import json
from collections.abc import Iterable
from pathlib import Path, PurePath, PurePosixPath

from starpulse.sessions.ports.multiplexer import Multiplexer, MultiplexerError

__all__ = ["NATIVE", "scope", "scope_through"]

#: The harness tools a lane's `tools` allow or leave out; a tool not listed here is never denied.
NATIVE = ("Agent", "Bash", "Edit", "Glob", "Grep", "NotebookEdit", "Read", "WebFetch", "WebSearch", "Write")


# Prints the settings and the ledger, each ended by a NUL, and nothing when the worktree folder is not there
_READ = """
[ -d "$1" ] || exit 0
for file in "$1/.claude/settings.local.json" "$1/.claude/lane_scope.json"; do
    if [ -e "$file" ]; then cat "$file" || exit 1; fi
    printf '\\0'
done
"""
# Stages both files before renaming either. The ledger first names the old and the new denials, so a write cut off
# between two renames never leaves one of ours to be read as the operator's. Input: the settings' length, the two
# ledgers, a line each, then the settings; a short transfer replaces nothing
_WRITE = """
set -e
mkdir -p "$1/.claude"
cd "$1/.claude"
trap 'rm -f settings.local.json.tmp lane_scope.json.tmp' EXIT
IFS= read -r length
IFS= read -r both
IFS= read -r ours
if [ -e settings.local.json ]; then cp -p settings.local.json settings.local.json.tmp; fi
cat > settings.local.json.tmp
[ "$(wc -c < settings.local.json.tmp)" -eq "$length" ]
printf '%s' "$both" > lane_scope.json.tmp
mv lane_scope.json.tmp lane_scope.json
mv settings.local.json.tmp settings.local.json
# the scope is in place now, and the ledger naming both reads the same
printf '%s' "$ours" > lane_scope.json.tmp && mv lane_scope.json.tmp lane_scope.json || :
"""
# hands `$2` to the script `$3` on its input, for an adapter that passes none
_PIPED = 'printf %s "$2" | sh -c "$3" sh "$1"'


def _rescoped(
    worktree: PurePath, settings: str, ledger: str, allowed: Iterable[str]
) -> tuple[str, set[str], list[str]]:
    """The settings text that denies the native tools outside `allowed`, from the text of each file, empty when it is
    absent; then the denials `ledger` recorded and the ones added now. Raises `MultiplexerError` naming `worktree` when
    either file is not the JSON it expects."""
    try:
        document = json.loads(settings or "{}")
        permissions = document.setdefault("permissions", {})
        recorded, deny = json.loads(ledger or "[]"), permissions.get("deny", [])
        if not (isinstance(recorded, list) and isinstance(deny, list)):  # a string would be read letter by letter
            raise TypeError("the denials are not a list")
        ours = set(recorded)
        kept = [rule for rule in deny if rule not in ours]
        allowed = set(allowed)
        added = [tool for tool in NATIVE if allowed and tool not in allowed and tool not in kept]
        permissions["deny"] = [*kept, *added]
    except (AttributeError, TypeError, ValueError) as exc:  # not JSON, or JSON of another shape
        raise MultiplexerError(f"the settings in {worktree} cannot be read: {exc}") from exc
    return json.dumps(document, indent=2) + "\n", ours, added


def scope(worktree: Path, allowed: Iterable[str]) -> None:
    """Deny the native tools outside `allowed` in `worktree`'s local settings. A lane that allows none is not scoped,
    so a policy with no tool rows strands no session. A rule the operator wrote stays: only the denials this function
    added, recorded beside the settings, are replaced. Raises `MultiplexerError` when a file is not the JSON it expects."""
    directory = worktree / ".claude"
    path, ledger = directory / "settings.local.json", directory / "lane_scope.json"
    settings, _, added = _rescoped(
        worktree, path.read_text() if path.exists() else "", ledger.read_text() if ledger.exists() else "", allowed
    )
    directory.mkdir(parents=True, exist_ok=True)
    path.write_text(settings)
    ledger.write_text(json.dumps(added))


def scope_through(route: Multiplexer, worktree: PurePosixPath, allowed: Iterable[str]) -> None:
    """`scope` for a `worktree` on the machine `route` reaches; a folder that is not there is left alone. Raises
    `MultiplexerError` when the scope was not written."""

    def ran(script: str, *args: str, stdin: str | None = None) -> str:
        done = route.run(["sh", "-c", script, "sh", str(worktree), *args], PurePosixPath("/"), stdin)
        if done.exit_code:
            raise MultiplexerError(done.output.strip() or f"the command exited {done.exit_code}")
        return done.output

    if not (read := ran(_READ)):
        return
    try:
        before, ledger, _ = read.split("\0")
    except ValueError as exc:
        raise MultiplexerError(f"the settings in {worktree} cannot be read: {exc}") from exc
    settings, ours, added = _rescoped(worktree, before, ledger, allowed)
    both = json.dumps(sorted(ours.union(added)))
    payload = f"{len(settings.encode())}\n{both}\n{json.dumps(added)}\n{settings}"
    if route.takes_input:
        ran(_WRITE, stdin=payload)
    else:
        ran(_PIPED, payload, _WRITE)
