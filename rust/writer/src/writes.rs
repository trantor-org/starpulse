//! The named writes, each a typed record. A record of another shape is refused before the store is touched; each write
//! judges its rules in its own transaction, so a refusal keeps nothing.

use rusqlite::types::Type;
use rusqlite::{ToSql, Transaction, params_from_iter};
use serde::de::DeserializeOwned;
use serde::{Deserialize, Deserializer};
use serde_json::{Map, Value};
use uuid::Uuid;

use crate::activation::{ActivateMachine, RetireMachine};
use crate::create::CreateTasks;
use crate::docs::PutDocs;
use crate::machines::Machines;
use crate::milestones::{CreateMilestone, UpdateMilestone};
use crate::notes::{CommentTask, RememberTask};
use crate::policies::{PutPolicy, RetirePolicy};
use crate::save::SaveTask;
use crate::store::Cache;
use crate::task_write::TaskWrite;
use crate::upkeep::{DeclareMachines, DropMachineRows, Prune, PutGeometry, SettleOutbox};
use crate::{
    adapters, create, events, harness, history, links, preferences, pulls, runs, scheduler,
    sessions,
};

pub(crate) use starpulse_engine::Stop;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Request {
    write: String,
    record: Value,
}

pub(crate) enum Write {
    SchedulerSettings(SchedulerSettings),
    QuietHours(QuietHours),
    Harness(Harness),
    SessionCap(SessionCap),
    Limits(Limits),
    UiPreferences(UiPreferences),
    HarnessConfig(HarnessConfig),
    AdapterConfig(AdapterConfig),
    /// Judged before its batch; no task write keeps a row of it yet.
    Judged(Box<TaskWrite>),
    CreateTasks(Box<CreateTasks>),
    SaveTask(Box<SaveTask>),
    CommentTask(CommentTask),
    RememberTask(RememberTask),
    AppendRun(AppendRun),
    ImportRuns(ImportRuns),
    AppendEvent(AppendEvent),
    RecordLane(RecordLane),
    SavePulls(SavePulls),
    StoreCardPulls(StoreCardPulls),
    BindSession(sessions::Binding),
    AddSpend(AddSpend),
    PutTaskLink(links::Put),
    RemoveTaskLink(links::Remove),
    CreateMilestone(Box<CreateMilestone>),
    UpdateMilestone(Box<UpdateMilestone>),
    PutDocs(PutDocs),
    ActivateMachine(Box<ActivateMachine>),
    RetireMachine(RetireMachine),
    PutPolicy(PutPolicy),
    RetirePolicy(RetirePolicy),
    DeclareMachines(DeclareMachines),
    DropMachineRows(DropMachineRows),
    PutGeometry(PutGeometry),
    SettleOutbox(SettleOutbox),
    Prune(Prune),
}

impl Write {
    /// The write one request line names, or why it is refused.
    pub(crate) fn parse(line: &[u8]) -> Result<Self, String> {
        let Request { write, record } =
            serde_json::from_slice(line).map_err(|error| error.to_string())?;
        match write.as_str() {
            "put_scheduler_settings" => typed(record).map(Self::SchedulerSettings),
            "set_quiet_hours" => typed(record).map(Self::QuietHours),
            "set_harness" => typed(record).map(Self::Harness),
            "set_session_cap" => typed(record).map(Self::SessionCap),
            "set_limits" => typed(record).map(Self::Limits),
            "patch_ui_preferences" => typed(record).map(Self::UiPreferences),
            "patch_harness_config" => typed(record).map(Self::HarnessConfig),
            "put_adapter_config" => typed(record).map(Self::AdapterConfig),
            "judge_task_write" => typed(record).map(Self::Judged),
            "create_tasks" => typed(record).map(Self::CreateTasks),
            "save_task" => typed(record).map(Self::SaveTask),
            "comment_task" => typed(record).map(Self::CommentTask),
            "remember_task" => typed(record).map(Self::RememberTask),
            "append_run" => typed(record).map(Self::AppendRun),
            "import_runs" => typed(record).map(Self::ImportRuns),
            "append_event" => typed(record).map(Self::AppendEvent),
            "record_lane" => typed(record).map(Self::RecordLane),
            "save_pulls" => typed(record).map(Self::SavePulls),
            "store_card_pulls" => typed(record).map(Self::StoreCardPulls),
            "bind_session" => typed(record).map(Self::BindSession),
            "add_spend" => typed(record).map(Self::AddSpend),
            "put_task_link" => typed(record).map(Self::PutTaskLink),
            "remove_task_link" => typed(record).map(Self::RemoveTaskLink),
            "create_milestone" => typed(record).map(Self::CreateMilestone),
            "update_milestone" => typed(record).map(Self::UpdateMilestone),
            "put_docs" => typed(record).map(Self::PutDocs),
            "activate_machine" => typed(record).map(Self::ActivateMachine),
            "retire_machine" => typed(record).map(Self::RetireMachine),
            "put_policy" => typed(record).map(Self::PutPolicy),
            "retire_policy" => typed(record).map(Self::RetirePolicy),
            "declare_machines" => typed(record).map(Self::DeclareMachines),
            "drop_machine_rows" => typed(record).map(Self::DropMachineRows),
            "put_geometry" => typed(record).map(Self::PutGeometry),
            "settle_outbox" => typed(record).map(Self::SettleOutbox),
            "prune" => typed(record).map(Self::Prune),
            _ => Err(format!("no write is called {write:?}")),
        }
    }

    /// The task write whose rules are judged before its batch, none for a write that judges in its own savepoint.
    pub(crate) fn judged(&self) -> Option<&TaskWrite> {
        match self {
            Self::Judged(write) => Some(write),
            _ => None,
        }
    }

    /// Whether its rules are read before its batch.
    pub(crate) fn prejudged(&self) -> bool {
        matches!(self, Self::Judged(_) | Self::CreateTasks(_))
    }

    pub(crate) fn apply(
        &self,
        transaction: &Transaction,
        machines: &mut Machines,
        rules: &mut Cache,
        judged: Option<create::Judged>,
    ) -> Result<Value, Stop> {
        let made = match self {
            Self::SchedulerSettings(record) => scheduler::put(transaction, &record.changes.named()),
            Self::QuietHours(record) => {
                scheduler::put(transaction, &scheduler::quiet_hours(&record.window)?)
            }
            Self::Harness(record) => {
                let changes = scheduler::harness(&record.harness, |name| match &record.declared {
                    Some(declared) => harness::can_start(transaction, declared, name),
                    None => Ok(true),
                })?;
                scheduler::put(transaction, &changes)
            }
            Self::SessionCap(record) => scheduler::put(
                transaction,
                &scheduler::session_cap(&record.harness, &record.cap)?,
            ),
            Self::Limits(record) => {
                scheduler::put(transaction, &scheduler::limits(&record.limits)?)
            }
            Self::UiPreferences(record) => {
                preferences::patch(transaction, &record.patch, record.judge_only)
            }
            Self::HarnessConfig(record) => harness::patch(
                transaction,
                &harness::Patch {
                    tiers: record.tiers.as_ref(),
                    harnesses: &record.harnesses,
                    selected: record.selected.as_deref(),
                    judge_selected: record.judge_selected,
                    declared: &record.declared,
                },
            ),
            Self::AdapterConfig(record) => adapters::put(
                transaction,
                &record.adapter,
                record.enabled,
                record.settings.as_ref(),
                &record.unreadable,
                &record.updated_on,
            ),
            Self::Judged(_) => Ok(()),
            Self::CreateTasks(record) => {
                return record.apply(transaction, machines, rules, judged);
            }
            Self::SaveTask(record) => return record.apply(transaction, machines, rules),
            Self::CommentTask(record) => return record.apply(transaction),
            Self::RememberTask(record) => return record.apply(transaction),
            Self::AppendRun(record) => runs::publish(transaction, &record.event_id, &record.entry),
            Self::ImportRuns(record) => {
                runs::import(transaction, &record.instance, &record.entries)
            }
            Self::AppendEvent(record) => {
                return events::append(
                    transaction,
                    machines,
                    &record.stream,
                    &record.event_id,
                    &record.fields,
                    record.task_keys.as_deref(),
                    record.edge.as_ref(),
                );
            }
            Self::RecordLane(record) => {
                return history::lane(
                    transaction,
                    &record.event_id,
                    &record.task,
                    &record.status,
                    record.at,
                    record.actor.as_deref(),
                    record.event.as_ref(),
                )
                .map(Value::Bool);
            }
            Self::SavePulls(record) => return pulls::save(transaction, &record.pulls),
            Self::StoreCardPulls(record) => pulls::store_cards(transaction, &record.prs),
            Self::BindSession(record) => sessions::bind(transaction, record),
            Self::AddSpend(record) => {
                return sessions::spend(
                    transaction,
                    &record.id,
                    &record.steps,
                    record.ran.as_ref(),
                )
                .map(Value::Bool);
            }
            Self::PutTaskLink(record) => return links::put(transaction, record),
            Self::RemoveTaskLink(record) => return links::remove(transaction, record),
            Self::CreateMilestone(record) => return record.apply(transaction, machines),
            Self::UpdateMilestone(record) => return record.apply(transaction),
            Self::PutDocs(record) => return record.apply(transaction),
            Self::ActivateMachine(record) => return record.apply(transaction),
            Self::RetireMachine(record) => return record.apply(transaction),
            Self::PutPolicy(record) => return record.apply(transaction),
            Self::RetirePolicy(record) => return record.apply(transaction),
            Self::DeclareMachines(record) => record.apply(transaction),
            Self::DropMachineRows(record) => record.apply(transaction),
            Self::PutGeometry(record) => record.apply(transaction),
            Self::SettleOutbox(record) => record.apply(transaction),
            Self::Prune(record) => return record.apply(transaction),
        };
        made.map(|()| Value::Bool(true))
    }
}

fn typed<T: DeserializeOwned>(record: Value) -> Result<T, String> {
    serde_json::from_value(record).map_err(|error| error.to_string())
}

/// The value the JSON column `column` keeps; one that does not read fails the write, so nothing is written over it.
pub(crate) fn from_text<T: DeserializeOwned>(column: usize, text: &str) -> rusqlite::Result<T> {
    serde_json::from_str(text).map_err(|error| {
        rusqlite::Error::FromSqlConversionFailure(column, Type::Text, Box::new(error))
    })
}

/// The text a JSON column keeps; serializing a parsed value cannot fail.
pub(crate) fn to_text<T: serde::Serialize>(value: &T) -> String {
    serde_json::to_string(value).expect("a parsed value serializes")
}

/// Insert the row `key` names with `columns` under a new id, or set only those columns of the row already there.
pub(crate) fn upsert(
    transaction: &Transaction,
    table: &str,
    key: &str,
    value: &dyn ToSql,
    columns: &[(&str, &dyn ToSql)],
) -> rusqlite::Result<()> {
    let names: String = columns.iter().flat_map(|&(name, _)| [", ", name]).collect();
    let places = ", ?".repeat(columns.len());
    let set: Vec<String> = columns
        .iter()
        .map(|(name, _)| format!("{name} = excluded.{name}"))
        .collect();
    let then = if set.is_empty() {
        "NOTHING".to_owned()
    } else {
        format!("UPDATE SET {}", set.join(", "))
    };
    let statement = format!(
        "INSERT INTO {table} (id, {key}{names}) VALUES (?, ?{places}) ON CONFLICT ({key}) DO {then}"
    );
    let id = Uuid::now_v7().to_string();
    let values = [&id as &dyn ToSql, value]
        .into_iter()
        .chain(columns.iter().map(|(_, value)| *value));
    transaction.execute(&statement, params_from_iter(values))?;
    Ok(())
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct SchedulerSettings {
    changes: Changes,
}

/// A field the record names, told apart from one it leaves out even when its value is null.
fn named<'de, T: Deserialize<'de>, D: Deserializer<'de>>(
    deserializer: D,
) -> Result<Option<T>, D::Error> {
    T::deserialize(deserializer).map(Some)
}

macro_rules! changes {
    ($($column:ident: $type:ty,)*) => {
        #[derive(Deserialize)]
        #[serde(deny_unknown_fields)]
        struct Changes {
            $(#[serde(default, deserialize_with = "named")] $column: Option<$type>,)*
        }

        impl Changes {
            /// Each column the record names, with its value.
            fn named(&self) -> Map<String, Value> {
                let mut columns = Map::new();
                $(if let Some(value) = &self.$column {
                    columns.insert(stringify!($column).to_owned(), Value::from(value.clone()));
                })*
                columns
            }
        }
    };
}

changes! {
    enabled: bool,
    enabled_on: Option<String>,
    full_accounts: bool,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct QuietHours {
    window: Value,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Harness {
    harness: Value,
    /// The config the file declares, when the harness must be one that starts sessions.
    declared: Option<Value>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct SessionCap {
    harness: String,
    cap: Value,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Limits {
    limits: Map<String, Value>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct UiPreferences {
    patch: Map<String, Value>,
    /// Judge the row and keep nothing: a caller that writes other settings first learns of a refusal before them.
    judge_only: bool,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct HarnessConfig {
    tiers: Option<Vec<Value>>,
    harnesses: Vec<Map<String, Value>>,
    selected: Option<String>,
    judge_selected: bool,
    declared: Value,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct AdapterConfig {
    adapter: String,
    enabled: bool,
    settings: Option<Map<String, Value>>,
    unreadable: String,
    updated_on: String,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct AppendRun {
    event_id: String,
    entry: runs::Entry,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct ImportRuns {
    instance: String,
    entries: Vec<runs::Entry>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct AppendEvent {
    stream: String,
    event_id: String,
    fields: Map<String, Value>,
    task_keys: Option<String>,
    /// The `(from, to)` a state-only machine's event took, which its caller reads where the writer cannot.
    #[serde(default)]
    edge: Option<(String, String)>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct RecordLane {
    event_id: String,
    task: String,
    status: String,
    at: f64,
    actor: Option<String>,
    /// The lane entry a written move logs.
    event: Option<Map<String, Value>>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct SavePulls {
    pulls: Vec<pulls::Pull>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct StoreCardPulls {
    /// Each task's card pull requests, by the task's key.
    prs: Map<String, Value>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct AddSpend {
    /// Names the write, so one sent again after the writer went before answering counts once.
    id: String,
    steps: Vec<sessions::Step>,
    ran: Option<sessions::Ran>,
}
