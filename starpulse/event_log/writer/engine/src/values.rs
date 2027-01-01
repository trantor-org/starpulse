//! The session, capacity, job and run values the write rules compare and store, as `contracts.values.store_values` declares them.

/// How a session's link to a task stands.
pub mod session_state {
    pub const WORKING: &str = "working";
    pub const SETTLED: &str = "settled";
    pub const STOPPED: &str = "stopped";
    pub const ENDED: &str = "ended";
}

/// The capacities an operator sets a limit on.
pub mod dimension {
    pub const CPU: &str = "cpu";
    pub const MEMORY: &str = "memory";
}

/// The status of a run or a step.
pub mod run_status {
    pub const NOT_STARTED: &str = "NOT_STARTED";
    pub const QUEUED: &str = "QUEUED";
    pub const RUNNING: &str = "RUNNING";
    pub const SUCCEEDED: &str = "SUCCEEDED";
    pub const FAILED: &str = "FAILED";
    pub const ABORTED: &str = "ABORTED";
    pub const SKIPPED: &str = "SKIPPED";
}

/// How a run of a policy action stands.
pub mod action_outcome {
    pub const WAITING: &str = "WAITING";
    pub const FAILED: &str = "FAILED";
}
