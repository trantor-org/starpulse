#!/bin/sh
# Run a command inside the host's `tests.slice` cgroup when it has one, else run it in place.
#
# A host that budgets test CPU declares a systemd slice named tests.slice and lets its test users start transient
# tests-*.scope units. This script asks systemd to put its own process in such a scope, then execs the command, so the
# command and everything it forks run in the slice; systemd moves the process after the call returns, so it waits (up to
# 2 s) for the move before the command starts. A host without the slice or without busctl runs the command
# untouched; a host whose systemd refuses the scope prints one warning and does too. ci/tests_slice.py does the same for pytest.
# Before the move it waits, up to 15 min, while the slice's memory pressure is at 20% or its non-file memory at 85% of
# memory.high: a slice the kernel already throttles stalls every test in it.
#
#   in-tests-slice.sh vitest run
root=${CGROUP_ROOT:-/sys/fs/cgroup}
self=${SELF_CGROUP:-/proc/self/cgroup}
squeezed() {
  awk -v slice="$root/tests.slice" 'BEGIN {
    getline line < (slice "/memory.pressure"); split(line, f, /[ =]/)
    getline current < (slice "/memory.current"); getline high < (slice "/memory.high")
    while ((getline line < (slice "/memory.stat")) > 0) if (line ~ /^file /) { split(line, s, " "); file = s[2] }
    exit !((f[1] == "some" && f[3] + 0 >= 20) || (high ~ /^[0-9]+$/ && current - file >= 0.85 * high))
  }'
}

if command -v busctl >/dev/null 2>&1 && [ -d "$root/tests.slice" ] && ! grep -q '/tests.slice/' "$self"; then
  if squeezed; then
    echo "in-tests-slice: waiting for memory headroom in tests.slice" >&2
    waited=0
    while squeezed && [ "$waited" -lt 900 ]; do
      sleep 5
      waited=$((waited + 5))
    done
    if squeezed; then echo "in-tests-slice: tests.slice still squeezed after 900s; running anyway" >&2; fi
  fi
  if err=$(busctl call org.freedesktop.systemd1 /org/freedesktop/systemd1 org.freedesktop.systemd1.Manager \
    StartTransientUnit 'ssa(sv)a(sa(sv))' "tests-vitest-$$.scope" fail 2 PIDs au 1 "$$" Slice s tests.slice 0 2>&1 >/dev/null); then
    tries=0
    while [ "$tries" -lt 20 ] && ! grep -q '/tests.slice/' "$self"; do
      sleep 0.1
      tries=$((tries + 1))
    done
  else
    echo "warning: not entering tests.slice: $err" >&2
  fi
fi
exec "$@"
