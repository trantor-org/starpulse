#!/bin/sh
# A task's workspace as a git worktree beside this project. Yours to change: `[workspace]` in .starpulse/starpulse.toml names it.
#   make <task>      prints the folder as its last line, making it unless it exists
#   remove <folder>  removes the worktree, unless it holds uncommitted work
set -eu
case "$1" in
make)
    folder="$(pwd -P)-$2"
    if [ ! -e "$folder/.git" ]; then
        if git rev-parse --verify --quiet "refs/heads/task/$2" >/dev/null; then
            git worktree add --quiet "$folder" "task/$2" >&2
        else
            git worktree add --quiet -b "task/$2" "$folder" >&2
        fi
    fi
    echo "$folder"
    ;;
remove)
    git worktree remove "$2"
    ;;
*)
    echo "usage: $0 make <task> | remove <folder>" >&2
    exit 2
    ;;
esac
