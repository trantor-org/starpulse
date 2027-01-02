//! The named writes, each a typed record. A record of another shape is refused before the store is touched; each write
//! judges its rules in its own transaction, so a refusal keeps nothing.

use rusqlite::Transaction;
use serde::de::DeserializeOwned;
use serde::{Deserialize, Deserializer};
use serde_json::{Map, Value, json};

use crate::activation::{ActivateMachine, RetireMachine};
use crate::actor_history::{CloseRuns, DiscardRun, KeepFailedRun, OpenRun};
use crate::check_results::KeepCheckResults;
use crate::create::CreateTasks;
use crate::docs::PutDocs;
use crate::edit::EditTask;
use crate::loaded::Cache;
use crate::machines::Machines;
use crate::milestones::{CreateMilestone, UpdateMilestone};
use crate::norms::KeepSpendNorm;
use crate::notes::{CommentTask, RememberTask};
use crate::policies::PutPolicy;
use crate::policy_writes::WritePolicy;
use crate::refusal::Invalid;
use crate::roles::PutRoles;
use crate::task_lists::{PutTaskKinds, PutTaskTypes};
use crate::task_write::TaskWrite;
use crate::upkeep::{DeclareMachines, Prune, PutGeometry, SettleOutbox};
use crate::workspaces::{EndWorkspace, KeepWorkspace};
use crate::{
    adapters, create, declared, events, harness, history, links, preferences, runs, scheduler,
};

pub(crate) use starpulse_engine::{Stop, from_text, to_text, upsert};
use starpulse_pulls::pulls;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Request {
    write: String,
    record: Value,
}

pub(crate) enum Write {
    SchedulerSettings(SchedulerSettings),
    SchedulerStatus(SchedulerStatus),
    QuietHours(QuietHours),
    Harness(Harness),
    SessionCap(SessionCap),
    Limits(Limits),
    UiPreferences(UiPreferences),
    HarnessConfig(HarnessConfig),
    AdapterConfig(AdapterConfig),
    Declared(Declared),
    /// Judged before its batch; no task write keeps a row of it yet.
    Judged(Box<TaskWrite>),
    CreateTasks(Box<CreateTasks>),
    EditTask(Box<EditTask>),
    CommentTask(CommentTask),
    RememberTask(RememberTask),
    AppendRun(AppendRun),
    ImportRuns(ImportRuns),
    PutRunError(PutRunError),
    AppendEvent(AppendEvent),
    RecordLane(RecordLane),
    SavePulls(SavePulls),
    StoreCardPulls(StoreCardPulls),
    BindSession(starpulse_sessions::Binding),
    MarkSession(starpulse_sessions::Mark),
    ChangeProfile(starpulse_sessions::Change),
    AddSpend(starpulse_sessions::Spend),
    KeepSpendNorm(KeepSpendNorm),
    PutTaskLink(links::Put),
    PutAnsweredTaskLink(Box<AnsweredLink>),
    RemoveTaskLink(links::Remove),
    CreateMilestone(Box<CreateMilestone>),
    UpdateMilestone(Box<UpdateMilestone>),
    PutDocs(PutDocs),
    ActivateMachine(Box<ActivateMachine>),
    RetireMachine(RetireMachine),
    OpenRun(OpenRun),
    CloseRuns(CloseRuns),
    DiscardRun(DiscardRun),
    KeepFailedRun(KeepFailedRun),
    KeepCheckResults(KeepCheckResults),
    KeepWorkspace(KeepWorkspace),
    EndWorkspace(EndWorkspace),
    PutPolicy(PutPolicy),
    JudgedPolicy(Box<WritePolicy>),
    PutRoles(PutRoles),
    PutTaskKinds(PutTaskKinds),
    PutTaskTypes(PutTaskTypes),
    DeclareMachines(DeclareMachines),
    PutGeometry(PutGeometry),
    SettleOutbox(SettleOutbox),
    Prune(Prune),
    /// Writes made as one: the first the store refuses keeps none of them.
    Together(Vec<Write>),
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Together {
    writes: Vec<Request>,
}

/// Make each of `writes` in turn, answering `{answers}`, or `{at, refused}` or `{at, invalid}` for the first one the
/// store refuses, which rolls them all back.
fn together(
    writes: &[Write],
    transaction: &Transaction,
    machines: &mut Machines,
    rules: &mut Cache,
) -> Result<Value, Stop> {
    transaction.execute_batch("SAVEPOINT together")?;
    let mut answers = Vec::new();
    let mut stopped = None;
    for (at, write) in writes.iter().enumerate() {
        match write.apply(transaction, machines, rules, None) {
            // the one write that says it did nothing with a bare `false`
            Ok(Value::Bool(false)) if matches!(write, Write::CommentTask(_)) => {
                let invalid = Invalid::new("no_comment", "the task takes no comment".to_owned());
                stopped = Some(json!({ "at": at, "invalid": invalid }));
            }
            Ok(answer) if answer.get("refused").is_none() => answers.push(answer),
            Ok(answer) => stopped = Some(json!({ "at": at, "refused": answer })),
            Err(Stop::Invalid(invalid)) => stopped = Some(json!({ "at": at, "invalid": invalid })),
            Err(stop) => return Err(stop),
        }
        if stopped.is_some() {
            transaction.execute_batch("ROLLBACK TO together")?;
            break;
        }
    }
    transaction.execute_batch("RELEASE together")?;
    Ok(stopped.unwrap_or_else(|| json!({ "answers": answers })))
}

impl Write {
    /// The write one request line names, or why it is refused.
    pub(crate) fn parse(line: &[u8]) -> Result<Self, String> {
        Self::named(serde_json::from_slice(line).map_err(|error| error.to_string())?)
    }

    fn named(Request { write, record }: Request) -> Result<Self, String> {
        match write.as_str() {
            "write_together" => typed::<Together>(record)?
                .writes
                .into_iter()
                .map(|held| match held.write.as_str() {
                    // one is judged before its batch, the other would nest a batch in a batch
                    "judge_task_write" | "write_together" => {
                        Err(format!("{:?} is not made with other writes", held.write))
                    }
                    _ => Self::named(held),
                })
                .collect::<Result<_, _>>()
                .map(Self::Together),
            "put_scheduler_settings" => typed(record).map(Self::SchedulerSettings),
            "put_scheduler_status" => typed(record).map(Self::SchedulerStatus),
            "set_quiet_hours" => typed(record).map(Self::QuietHours),
            "set_harness" => typed(record).map(Self::Harness),
            "set_session_cap" => typed(record).map(Self::SessionCap),
            "set_limits" => typed(record).map(Self::Limits),
            "patch_ui_preferences" => typed(record).map(Self::UiPreferences),
            "patch_harness_config" => typed(record).map(Self::HarnessConfig),
            "put_adapter_config" => typed(record).map(Self::AdapterConfig),
            "keep_declared" => typed(record).map(Self::Declared),
            "judge_task_write" => typed(record).map(Self::Judged),
            "create_tasks" => typed(record).map(Self::CreateTasks),
            "edit_task" => typed(record).map(Self::EditTask),
            "comment_task" => typed(record).map(Self::CommentTask),
            "remember_task" => typed(record).map(Self::RememberTask),
            "append_run" => typed(record).map(Self::AppendRun),
            "import_runs" => typed(record).map(Self::ImportRuns),
            "put_run_error" => typed(record).map(Self::PutRunError),
            "append_event" => typed(record).map(Self::AppendEvent),
            "record_lane" => typed(record).map(Self::RecordLane),
            "save_pulls" => typed(record).map(Self::SavePulls),
            "store_card_pulls" => typed(record).map(Self::StoreCardPulls),
            "bind_session" => typed(record).map(Self::BindSession),
            "mark_session" => typed(record).map(Self::MarkSession),
            "change_profile" => typed(record).map(Self::ChangeProfile),
            "add_spend" => typed(record).map(Self::AddSpend),
            "keep_spend_norm" => typed(record).map(Self::KeepSpendNorm),
            "put_task_link" => typed(record).map(Self::PutTaskLink),
            "put_answered_task_link" => typed(record).map(Self::PutAnsweredTaskLink),
            "remove_task_link" => typed(record).map(Self::RemoveTaskLink),
            "create_milestone" => typed(record).map(Self::CreateMilestone),
            "update_milestone" => typed(record).map(Self::UpdateMilestone),
            "put_docs" => typed(record).map(Self::PutDocs),
            "activate_machine" => typed(record).map(Self::ActivateMachine),
            "retire_machine" => typed(record).map(Self::RetireMachine),
            "open_run" => typed(record).map(Self::OpenRun),
            "close_runs" => typed(record).map(Self::CloseRuns),
            "discard_run" => typed(record).map(Self::DiscardRun),
            "keep_failed_run" => typed(record).map(Self::KeepFailedRun),
            "keep_check_results" => typed(record).map(Self::KeepCheckResults),
            "keep_workspace" => typed(record).map(Self::KeepWorkspace),
            "end_workspace" => typed(record).map(Self::EndWorkspace),
            "put_policy" => typed(record).map(Self::PutPolicy),
            "put_task_kinds" => typed(record).map(Self::PutTaskKinds),
            "put_task_types" => typed(record).map(Self::PutTaskTypes),
            "write_policy" => typed(record).map(Self::JudgedPolicy),
            "put_roles" => typed(record).map(Self::PutRoles),
            "declare_machines" => typed(record).map(Self::DeclareMachines),
            "put_geometry" => typed(record).map(Self::PutGeometry),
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
            Self::SchedulerStatus(record) => Ok(upsert(
                transaction,
                "scheduler_status",
                "slot",
                &1,
                &[("status", &to_text(&record.status))],
            )?),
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
            Self::HarnessConfig(record) => {
                let selected = match (record.judge_selected, &record.selected) {
                    (false, _) => None,
                    (true, Some(selected)) => Some(selected.clone()),
                    (true, None) => Some(scheduler::selected(transaction)?),
                };
                harness::patch(
                    transaction,
                    &harness::Patch {
                        tiers: record.tiers.as_ref(),
                        harnesses: &record.harnesses,
                        selected: selected.as_deref(),
                        declared: &record.declared,
                    },
                )
            }
            Self::Declared(record) => declared::keep(
                transaction,
                &record.accounts,
                &record.harnesses,
                &record.adapters,
                &record.updated_on,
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
            Self::Together(writes) => return together(writes, transaction, machines, rules),
            Self::CreateTasks(record) => {
                return record.apply(transaction, &mut events::Placing(machines), rules, judged);
            }
            Self::EditTask(record) => {
                return record.apply(transaction, &mut events::Placing(machines), rules);
            }
            Self::CommentTask(record) => return record.apply(transaction),
            Self::RememberTask(record) => return record.apply(transaction),
            Self::AppendRun(record) => {
                // queued for the relay to publish once committed; one the outbox still holds is not queued again
                runs::append(transaction, &record.event_id, &record.entry).and_then(|()| {
                    events::queue(transaction, "runs:events", &record.event_id, &record.entry)?;
                    Ok(())
                })
            }
            Self::ImportRuns(record) => {
                runs::import(transaction, &record.instance, &record.entries)
            }
            Self::PutRunError(record) => runs::put_error(
                transaction,
                &record.instance,
                &record.kind,
                record.error.as_deref(),
            ),
            Self::AppendEvent(record) => return record.apply(transaction, machines),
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
            Self::BindSession(record) => starpulse_sessions::bind(transaction, record),
            Self::MarkSession(record) => starpulse_sessions::mark(transaction, record),
            Self::ChangeProfile(record) => {
                return starpulse_sessions::change(transaction, record)
                    .map(|task| serde_json::json!({"task": task}));
            }
            Self::AddSpend(record) => {
                return starpulse_sessions::spend(transaction, record).map(Value::Bool);
            }
            Self::PutTaskLink(record) => return links::put(transaction, record),
            Self::PutAnsweredTaskLink(record) => return record.apply(transaction, machines),
            Self::RemoveTaskLink(record) => return links::remove(transaction, record),
            Self::CreateMilestone(record) => {
                return record.apply(transaction, &mut events::Placing(machines));
            }
            Self::UpdateMilestone(record) => return record.apply(transaction),
            Self::PutDocs(record) => return record.apply(transaction),
            Self::ActivateMachine(record) => return record.apply(transaction),
            Self::RetireMachine(record) => return record.apply(transaction),
            Self::OpenRun(record) => return record.apply(transaction),
            Self::DiscardRun(record) => return record.apply(transaction),
            Self::CloseRuns(record) => return record.apply(transaction),
            Self::KeepFailedRun(record) => return record.apply(transaction),
            Self::KeepCheckResults(record) => return record.apply(transaction),
            Self::KeepWorkspace(record) => return record.apply(transaction),
            Self::EndWorkspace(record) => return record.apply(transaction),
            Self::PutPolicy(record) => return record.apply(transaction),
            Self::JudgedPolicy(record) => return record.apply(transaction),
            Self::PutRoles(record) => return record.apply(transaction),
            Self::PutTaskKinds(record) => return record.apply(transaction),
            Self::PutTaskTypes(record) => return record.apply(transaction),
            Self::DeclareMachines(record) => record.apply(transaction),
            Self::PutGeometry(record) => record.apply(transaction),
            Self::KeepSpendNorm(record) => record.apply(transaction),
            Self::SettleOutbox(record) => record.apply(transaction),
            Self::Prune(record) => return record.apply(transaction),
        };
        made.map(|()| Value::Bool(true))
    }
}

fn typed<T: DeserializeOwned>(record: Value) -> Result<T, String> {
    serde_json::from_value(record).map_err(|error| error.to_string())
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
    account_rule: String,
    account_high_water_percent: i64,
    account_target: String,
    account_turn: String,
    account_out_of_usage: String,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct QuietHours {
    window: Value,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct SchedulerStatus {
    status: Map<String, Value>,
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
    enabled: Option<bool>,
    settings: Option<Map<String, Value>>,
    unreadable: String,
    updated_on: String,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Declared {
    accounts: Vec<(String, String)>,
    harnesses: Vec<String>,
    adapters: Vec<String>,
    updated_on: String,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct AppendRun {
    event_id: String,
    entry: starpulse_runs::fold::Entry,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct ImportRuns {
    instance: String,
    entries: Vec<starpulse_runs::fold::Entry>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct PutRunError {
    instance: String,
    kind: String,
    error: Option<String>,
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

/// A link and the event that says it was stored, appended only by the write that stores it.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct AnsweredLink {
    link: links::Put,
    answer: AppendEvent,
}

impl AnsweredLink {
    fn apply(&self, transaction: &Transaction, machines: &mut Machines) -> Result<Value, Stop> {
        let mut made = links::put(transaction, &self.link)?;
        made["queued"] = if made["written"] == true {
            self.answer.apply(transaction, machines)?[1].take()
        } else {
            Value::Null
        };
        Ok(made)
    }
}

impl AppendEvent {
    fn apply(&self, transaction: &Transaction, machines: &mut Machines) -> Result<Value, Stop> {
        events::append(
            transaction,
            machines,
            &self.stream,
            &self.event_id,
            &self.fields,
            self.task_keys.as_deref(),
            self.edge.as_ref(),
        )
    }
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
