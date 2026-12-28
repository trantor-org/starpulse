//! The session and capacity values the write rules compare and store, as `contracts.values.store_values` declares them.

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
