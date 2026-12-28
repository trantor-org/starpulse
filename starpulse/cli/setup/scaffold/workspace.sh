#!/bin/sh
# A task's workspace as a git worktree beside this project. Yours to change: `[workspace]` in .starpulse/starpulse.toml names it.
#   make <task>      prints the folder as its last line, making it unless it exists
#   remove <folder>  removes the worktree, unless it holds uncommitted work or a submodule commit no remote has
set -eu
case "$1" in
make)
    folder="$(pwd -P)-$2"
    if [ ! -e "$folder/.git" ]; then
        if git rev-parse --verify --quiet "refs/heads/task/$2" >/dev/null; then
            git worktree add --quiet "$folder" "task/$2" >&2
        else
            # another machine may have pushed the branch; an unreachable origin leaves the last fetched one, if any
            # the glob lets --prune drop the cached ref of a branch origin deleted, and matching nothing is no failure
            git fetch --quiet --prune origin "+refs/heads/task/$2*:refs/remotes/origin/task/$2*" 2>/dev/null || true
            if git rev-parse --verify --quiet "refs/remotes/origin/task/$2" >/dev/null; then
                git worktree add --quiet --track -b "task/$2" "$folder" "origin/task/$2" >&2
            else
                git worktree add --quiet -b "task/$2" "$folder" >&2
            fi
        fi
    fi
    echo "$folder"
    ;;
remove)
    # git removes a worktree holding a submodule only by force, so force it only when that loses nothing
    changed=$(git -C "$2" status --porcelain --untracked-files=normal --ignore-submodules=none)
    unpushed=$(git -C "$2" submodule --quiet foreach --recursive 'git rev-list --all --not --remotes')
    if [ -z "$changed$unpushed" ]; then
        git worktree remove --force "$2"
    else
        git worktree remove "$2"
    fi
    ;;
*)
    echo "usage: $0 make <task> | remove <folder>" >&2
    exit 2
    ;;
esac
