//! The merge holds a board's policies declare: a task one holds for is not done until its pull requests merge.

use serde_json::{Map, Value, json};
use starpulse_machine::Conditions;

/// The action of a binding that holds rather than runs.
const AWAIT_MERGE: &str = "await_merge";

/// The conditions of the `await_merge` bindings.
#[derive(Default)]
pub(crate) struct Holds(Vec<Conditions>);

impl Holds {
    pub(crate) fn load(bindings: &[Value]) -> Result<Self, String> {
        let held = bindings
            .iter()
            .filter(|binding| binding["action"]["kind"] == AWAIT_MERGE);
        held.map(|binding| {
            let mut conditions = Conditions::default();
            let every = json!({ "all": [] });
            conditions.add(
                binding
                    .get("condition")
                    .filter(|c| !c.is_null())
                    .unwrap_or(&every),
            )?;
            Ok(conditions)
        })
        .collect::<Result<_, String>>()
        .map(Self)
    }

    /// Whether a hold holds for the task whose front matter is `front`.
    pub(crate) fn awaits_merge(&self, front: &Map<String, Value>) -> bool {
        let mut facts = Map::new();
        facts.insert("task".to_owned(), json!([front]));
        self.0.iter().any(|conditions| conditions.holds(0, &facts))
    }
}
