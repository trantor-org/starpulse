//! The values a pull request's checks, conflict, state and task link take, as
//! `starpulse/contracts/values/pull_values.py` names them.

/// How a required check's report, or the rollup of a head's required checks, stands.
pub mod check_state {
    pub const PASSED: &str = "passed";
    pub const FAILING: &str = "failing";
}

/// A pull request record's word for one check's result, or for its checks as a whole.
pub mod check_result {
    pub const PASS: &str = "pass";
    pub const FAILING: &str = "failing";
    pub const PENDING: &str = "pending";
}

/// The checks of a pull request's verdict, which policies read.
pub mod checks_verdict {
    pub const PASSED: &str = "passed";
    pub const FAILED: &str = "failed";
    pub const PENDING: &str = "pending";
}

/// Whether a pull request merges cleanly.
pub mod conflict {
    pub const MERGEABLE: &str = "mergeable";
    pub const CONFLICTED: &str = "conflicted";
    pub const UNKNOWN: &str = "unknown";
}

/// The state of a proposed pull request in its verdict.
pub mod proposal_state {
    pub const OPEN: &str = "open";
    pub const MERGED: &str = "merged";
    pub const CLOSED: &str = "closed";
}

/// What a task's link says of a pull request.
pub mod link_role {
    pub const DELIVERS: &str = "delivers";
    pub const CITES: &str = "cites";
}

/// A role a link is only read under, never stored.
pub mod read_link_role {
    /// A `cites` link to a pull request another open task delivers.
    pub const REFERENCE: &str = "reference";
}
