//! The task field words the write rules compare, as `contracts.values.task_values` declares them: one module for each
//! Python class, under the class's name.

pub mod criteria_kind {
    pub const CHECK: &str = "check";
    pub const EVENT: &str = "event";
    pub const MILESTONE: &str = "milestone";
    pub const OPERATOR_ANSWER: &str = "operator_answer";
    pub const PAST_ANSWER: &str = "past_answer";
    pub const PUSHBACK: &str = "pushback";
}

pub mod effort_level {
    pub const HIGH: &str = "high";
}

pub mod gate {
    pub const START: &str = "start";
    pub const STOP: &str = "stop";
}

pub mod lift_name {
    pub const WAIT: &str = "wait";
}

pub mod model_class {
    pub const DEEP: &str = "deep";
    pub const STANDARD: &str = "standard";
}

pub mod proof_kind {
    pub const EVENT: &str = "event";
    pub const SIGN_OFF: &str = "sign-off";
    pub const WORD: &str = "word";
}

pub mod tier_name {
    pub const REGRESSION: &str = "regression";
}
