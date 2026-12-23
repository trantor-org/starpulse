// The box that asks a reason before it archives or freezes a task, drawn over the task view, with the writer's refusal in it.
import { useEffect, useState, type ReactNode } from "react";
import { archiveKey } from "./archive";
import type { KanbanTask } from "./kanbanModel";

export interface ReasonState {
  reason: string;
  /** Whether the reason typed is enough to send: any is, unless one is required. */
  ready: boolean;
  busy: boolean;
  refused: string | null;
  onReason: (reason: string) => void;
  cancel: () => void;
  confirm: () => void;
}

export interface ReasonConfirmProps extends ReasonState {
  task: KanbanTask;
  lane: string;
  /** What the box does, as its title, its hint and its refusal say it. */
  verb: "Archive" | "Freeze";
  label: ReactNode;
  placeholder: string;
  go: string;
  children: ReactNode;
}

const WORDS = {
  Archive: { box: "", button: "danger", hint: "archives", busy: "Archiving…", not: "Not archived" },
  Freeze: { box: " freeze", button: "ice", hint: "freezes", busy: "Freezing…", not: "Not frozen" },
};

export function ReasonConfirm({
  task,
  lane,
  verb,
  label,
  placeholder,
  go,
  children,
  reason,
  ready,
  busy,
  refused,
  onReason,
  cancel,
  confirm,
}: ReasonConfirmProps) {
  const words = WORDS[verb];
  return (
    <div id="efa" onClick={(event) => event.target === event.currentTarget && !busy && cancel()}>
      <div className={`box${words.box}`} role="alertdialog" aria-label={`${verb} ${task.id}`}>
        <h3>
          {verb} {task.id}?
        </h3>
        <div className="k">
          {task.title} · {lane}
        </div>
        {children}
        <label>
          <span>{label}</span>
          <textarea
            autoFocus
            value={reason}
            aria-label="Reason"
            disabled={busy}
            placeholder={placeholder}
            onChange={(e) => onReason(e.currentTarget.value)}
          />
        </label>
        {refused && (
          <div className="refused" role="alert">
            {words.not}: {refused}
          </div>
        )}
        <div className="row">
          <span className="hint">Esc cancels · Ctrl+Enter {words.hint}</span>
          <span className="acts">
            <button onClick={cancel} disabled={busy}>
              Cancel
            </button>
            <button className={words.button} disabled={busy || !ready} onClick={confirm}>
              {busy ? words.busy : refused ? "Try again" : go}
            </button>
          </span>
        </div>
      </div>
    </div>
  );
}

/** The box's state: it posts the trimmed reason, calls `done` on success and, on a refusal, stays open with the cause. Closing puts the focus back where it was. */
export function useReason({
  post,
  required = false,
  close,
  done,
}: {
  post: (reason: string) => Promise<{ ok: true } | { ok: false; reason: string }>;
  required?: boolean;
  close: () => void;
  done: (reason: string) => void;
}): ReasonState {
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [refused, setRefused] = useState<string | null>(null);
  const [opener] = useState(() => document.activeElement);
  const why = reason.trim();
  const ready = !required || !!why;
  const confirm = async () => {
    if (busy || !ready) return;
    setBusy(true);
    setRefused(null);
    const result = await post(why);
    setBusy(false);
    if (result.ok) done(why);
    else setRefused(result.reason);
  };
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      const action = archiveKey(event.key, event.ctrlKey, event.metaKey, busy);
      if (!action) return;
      event.preventDefault();
      event.stopImmediatePropagation();
      if (action === "cancel") close();
      else void confirm();
    };
    addEventListener("keydown", onKey, true);
    return () => removeEventListener("keydown", onKey, true);
  });
  useEffect(() => () => void (opener instanceof HTMLElement && opener.focus()), [opener]);
  return { reason, ready, busy, refused, onReason: setReason, cancel: close, confirm: () => void confirm() };
}
