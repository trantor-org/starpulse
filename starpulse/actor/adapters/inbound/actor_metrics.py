"""The task actor's series, counted with prometheus_client in a registry of their own.

Under `serve` the Pulls worker counts them in multiprocess mode (`views.adapters.outbound.worker_metrics`), so the Page
API serves them on `/metrics`. The gauges read the actor's state: `TaskActor.publish` sets them after each turn, and a
scrape reads the value the newest process set.
"""

import collections
from functools import partial

from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram, generate_latest

__all__ = [
    "AWAIT_MISSES_METRIC",
    "BUCKETS_S",
    "CHANGES_METRIC",
    "DERIVE_METRIC",
    "HANDOFF_METRIC",
    "HOOK_SINCE_METRIC",
    "IDLE_HOLDERS_METRIC",
    "IDLE_SINCE_METRIC",
    "LATENCY_METRIC",
    "LOCK_BLOCKED_METRIC",
    "LOCK_HOLD_METRIC",
    "MERGED_WAITING_METRIC",
    "MERGE_BOARD_WRITE_METRIC",
    "MERGE_LOCK_WAIT_METRIC",
    "MERGE_MOVE_METRIC",
    "MERGE_RECEIPT_LOCK_METRIC",
    "OTHER_REFUSAL",
    "PARK_RELEASE_BUCKETS_S",
    "PARK_RELEASE_METRIC",
    "PIN_HELD_METRIC",
    "PROJECTION_METRIC",
    "READ_ERRORS_METRIC",
    "READY_METRIC",
    "RECEIPT_DONE_METRIC",
    "RECOVERY_FINISHED_METRIC",
    "REFUSALS_METRIC",
    "SLOW_BUCKETS_S",
    "TOUCH_METRIC",
    "ActorMetrics",
]

REFUSALS_METRIC = "starpulse_task_actor_refusals_total"
#: The reason of a refusal no guard rule made: a hook, a store error or a raised exception.
OTHER_REFUSAL = "other"
PIN_HELD_METRIC = "starpulse_task_actor_pin_held"
RECOVERY_FINISHED_METRIC = "starpulse_task_actor_recovery_finished"
MERGED_WAITING_METRIC = "starpulse_task_actor_merged_review_waiting"
DERIVE_METRIC = "starpulse_task_actor_derive_seconds"
TOUCH_METRIC = "starpulse_task_actor_touches_total"
CHANGES_METRIC = "starpulse_task_actor_changes_total"
IDLE_HOLDERS_METRIC = "starpulse_task_actor_idle_holders"
IDLE_SINCE_METRIC = "starpulse_task_actor_idle_holder_since_timestamp_seconds"
READY_METRIC = "starpulse_task_actor_ready_tasks"
HOOK_SINCE_METRIC = "starpulse_task_actor_hook_since_timestamp_seconds"
READ_ERRORS_METRIC = "starpulse_task_actor_read_errors_total"
AWAIT_MISSES_METRIC = "starpulse_task_actor_await_misses_total"
LATENCY_METRIC = "starpulse_task_actor_latency_seconds"
#: The upper bounds of the latency histogram's buckets, in seconds; the count past the last is the `+Inf` bucket's.
BUCKETS_S = (0.001, 0.0025, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0, 60.0)
PROJECTION_METRIC = "starpulse_task_actor_projection_seconds"
HANDOFF_METRIC = "starpulse_task_actor_handoff_seconds"
MERGE_MOVE_METRIC = "starpulse_task_merge_move_seconds"
PARK_RELEASE_METRIC = "starpulse_task_park_release_seconds"
RECEIPT_DONE_METRIC = "starpulse_task_receipt_done_seconds"
MERGE_RECEIPT_LOCK_METRIC = "starpulse_task_actor_merge_receipt_lock_seconds"
MERGE_LOCK_WAIT_METRIC = "starpulse_task_actor_merge_lock_wait_seconds"
MERGE_BOARD_WRITE_METRIC = "starpulse_task_actor_merge_board_write_seconds"
LOCK_HOLD_METRIC = "starpulse_task_actor_lock_hold_seconds"
LOCK_BLOCKED_METRIC = "starpulse_task_actor_lock_blocked_seconds_total"
#: Few bounds: one series per bound per caller, and the sum and count already give each caller's time and passes.
HOLD_BUCKETS_S = (0.05, 0.25, 1.0, 2.5, 10.0)
#: The bounds of the projection and handoff histograms: a pin walk takes seconds, and the 10 s bound is the measure.
SLOW_BUCKETS_S = (0.1, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0, 60.0, 120.0, 300.0, 600.0)
#: The bounds of the park-release histogram: a release takes seconds, and a late one hours.
PARK_RELEASE_BUCKETS_S = (1.0, 10.0, 60.0, 300.0, 900.0, 3600.0, 14400.0, 43200.0)


class ActorMetrics:
    def __init__(self) -> None:
        self.registry = registry = CollectorRegistry()
        #: How many times each task's waits were derived, for the tests and a diagnosis.
        self.derivations: collections.Counter[str] = collections.Counter()
        #: Reads made off the actor's lock, which move a count with no row delta or store save.
        self.pull_revision = 0
        #: The last scrape's merged Review and idle holder counts, what they were read at, and until when they hold.
        self.counted: tuple[tuple[int, int, int], float, int, tuple[int, float, int]] | None = None
        counter, histogram = partial(Counter, registry=registry), partial(Histogram, registry=registry)
        gauge = partial(Gauge, registry=registry, multiprocess_mode="mostrecent")  # one actor: no `pid` label
        self.refusals = counter(REFUSALS_METRIC, "Writes the board refused to the task actor.", ["reason"])
        self.refusals.labels(OTHER_REFUSAL)
        self.latency = histogram(
            LATENCY_METRIC, "Seconds from the task actor observing a fact to its write landing.", buckets=BUCKETS_S
        )
        self.projection = histogram(
            PROJECTION_METRIC,
            "Seconds each projection of the pull request store ran, the pin walk included.",
            buckets=SLOW_BUCKETS_S,
        )
        self.handoff = histogram(
            HANDOFF_METRIC,
            "Seconds from a pull request store save to the task actor reading it.",
            buckets=SLOW_BUCKETS_S,
        )
        self.merge_move = histogram(
            MERGE_MOVE_METRIC,
            "Seconds from a pull request's merge to the write that moved its task.",
            buckets=SLOW_BUCKETS_S,
        )
        self.park_release = histogram(
            PARK_RELEASE_METRIC,
            "Seconds from an event a parked task waited on to the write that released it.",
            buckets=PARK_RELEASE_BUCKETS_S,
        )
        self.receipt_done = histogram(
            RECEIPT_DONE_METRIC,
            "Seconds from receiving a merge webhook to the write that moved its task.",
            buckets=BUCKETS_S,
        )
        self.merge_receipt_lock = histogram(
            MERGE_RECEIPT_LOCK_METRIC,
            "Seconds from receiving a merge webhook to holding the task actor's lock: the inbox save, the claim, the "
            "write and the lock wait.",
            buckets=BUCKETS_S,
        )
        self.merge_lock_wait = histogram(
            MERGE_LOCK_WAIT_METRIC, "Seconds a merge webhook waited for the task actor's lock.", buckets=BUCKETS_S
        )
        self.merge_board_write = histogram(
            MERGE_BOARD_WRITE_METRIC,
            "Seconds the board write that moved a merged pull request's task took.",
            buckets=BUCKETS_S,
        )
        self.lock_hold = histogram(
            LOCK_HOLD_METRIC, "Seconds each caller held the task actor's lock.", ["holder"], buckets=HOLD_BUCKETS_S
        )
        self.lock_blocked = counter(
            LOCK_BLOCKED_METRIC,
            "Seconds a caller waited for the task actor's lock behind each holder.",
            ["waiter", "holder"],
        )
        self.derive = histogram(
            DERIVE_METRIC,
            "Seconds each derivation of a task's waits ran, by lane and whether a board hook ran.",
            ["lane", "hook"],
            buckets=SLOW_BUCKETS_S,
        )
        self.touches = counter(
            TOUCH_METRIC, "Times a source touched a task to derive it, by the lane the task was in.", ["lane", "source"]
        )
        self.changes = counter(
            CHANGES_METRIC,
            "Task record writes the task actor heard, by the task's lane, the writer, the fields written and what the "
            "change led to: quiet, unsettled, derived, or unmatched when no record change was handled for it.",
            ["lane", "writer", "fields", "outcome"],
        )
        self.read_errors = counter(
            READ_ERRORS_METRIC, "Reads of a pull request's facts or of main's health that failed, by read.", ["read"]
        )
        self.await_misses = counter(
            AWAIT_MISSES_METRIC,
            "Awaits whose bound fell with no end event, by await: a defect of the source.",
            ["await"],
        )
        self.recovery_finished = gauge(
            RECOVERY_FINISHED_METRIC, "1 once the start indexed the open tasks and sent what they were owed, else 0."
        )
        self.pin_held = gauge(
            PIN_HELD_METRIC, "Waiting tasks whose dependencies are done but wait for a pin bump to merge."
        )
        self.merged_waiting = gauge(
            MERGED_WAITING_METRIC,
            "Review tasks with a merged pull request that have not reached Done, including one whose move was refused.",
        )
        self.idle_holders = gauge(
            IDLE_HOLDERS_METRIC,
            "In Progress tasks whose session is settled with no CI check or awaited machine to wait on.",
        )
        self.idle_since = gauge(
            IDLE_SINCE_METRIC, "Epoch seconds the longest-settled such session became so; 0 when none."
        )
        self.ready = gauge(READY_METRIC, "Tasks in the Ready lane.")
        self.hook_since = gauge(
            HOOK_SINCE_METRIC, "When the oldest queued or running hook call was queued; 0 when none."
        )

    def exposition(self) -> str:
        return generate_latest(self.registry).decode()
