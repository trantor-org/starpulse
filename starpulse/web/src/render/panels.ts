// The click panel's content. The renderer owns when it opens; it floats over the level and never refits it.
import { queryString } from "../shared/nav";
import type { FanRow, QueueRow } from "../features/fanout/fan";
import type { Sky } from "./sky";
import type { RawTask } from "../api";

export const esc = (s: unknown) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]!);

const RUNNERS: Record<string, string> = { temporal: "Temporal", github: "GitHub", woodpecker: "Woodpecker" };
/** The runner a DAG name's instance prefix names, as the `Run in …` links say it. */
export const runner = (name: string) => {
  const instance = name.split("/")[0];
  return RUNNERS[instance] ?? instance.charAt(0).toUpperCase() + instance.slice(1);
};

const link = (href: string, text: string) => `<a href="${esc(href)}" target="_blank" rel="noopener">${esc(text)}</a>`;

/** A task's link: this page's own Kanban, which opens on it. */
export function taskLink(id: string, text: string, search = globalThis.location?.search ?? ""): string {
  const params = new URLSearchParams(search);
  params.set("view", "kanban");
  params.set("task", id);
  return `<a href="${esc(queryString(params))}">${esc(text)}</a>`;
}

/** The machines line of a task's panel: each machine it sits on and its state there. */
export const machinesLine = (rows: { machine: string; state: string }[]) => rows.map((s) => `${esc(s.machine)} · ${esc(s.state)}`).join("<br>") || "none";

/** The panel of one Board task: where it stands, what it waits on, its pull requests and the machines it sits on, which its Detail fills in once read; its description is the Kanban's. */
export function taskPanel(o: RawTask, sky: Sky, stateName: (id: string) => string, search = globalThis.location?.search ?? ""): string {
  const onBoard = (id: string, text: string) => taskLink(id, text, search);
  const machines = Object.values(sky.flows).filter((f) => f.name !== "board").flatMap((f) => f.agents.filter((s) => s.task === o.id).map((s) => ({ machine: f.name, state: s.state })));
  const deps = (o.dependencies ?? []).map((id) => onBoard(id, id));
  const prs = (o.prs ?? []).map((url) => link(url, `#${/(\d+)\/?$/.exec(url)?.[1] ?? url}`));
  return `<span class="x">✕</span><div class="k">task · click another dot or empty space to close</div><h2>${esc(o.id)} — ${esc(o.title)}</h2>
    <table><tr><td>Status</td><td>${esc(stateName(o.state))}</td></tr><tr><td>Model</td><td>${esc(o.model)}</td></tr><tr><td>Effort</td><td>${esc(o.effort ?? "")}</td></tr>
    <tr><td>Labels</td><td>${(o.labels ?? []).map((l) => `<span class="chip">${esc(l)}</span>`).join("")}</td></tr>
    <tr><td>Depends on</td><td>${deps.join(", ") || "none"}</td></tr><tr><td>Pull request</td><td>${prs.join(", ") || "none"}</td></tr>
    <tr><td>Machines</td><td class="machines">${machines.length ? machinesLine(machines) : "reading…"}</td></tr></table>
    <div class="note">${onBoard(o.id, "Open on board ↗")}</div>`;
}

/** Minutes and seconds of a duration. */
export const mmss = (s: number) => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, "0")}`;

/** The Queue row's value: the pool's running count against its cap, this DAG's share when others share it, and a bar. */
export function queueCell(q: QueueRow): string {
  const state = q.full ? "full" : "";
  return `${esc(q.pool)} · <b class="qn ${state}">${q.running}</b> of ${q.cap} running${q.mine !== q.running ? ` (${q.mine} of them this DAG)` : ""}${q.queued ? ` · ${q.queued} queued` : ""}
    <div class="qbar"><i class="${state}" style="width:${q.cap ? Math.min(100, (q.running / q.cap) * 100) : 0}%"></i></div>`;
}

const fanRow = (r: FanRow, taskHref: (task: string) => string) => {
  const strip = r.strip.map((s) => `<i class="${r.state === "queued" || s.status === "not_started" ? "" : s.status}" title="${esc(s.name)}"></i>`).join("");
  const failedAt = r.strip.find((s) => s.status === "failed")?.name ?? r.step;
  const what =
    r.state === "queued" ? "queued for a slot"
    : r.state === "failed" ? `<b class="bad">failed at ${esc(failedAt)}</b>`
    : r.state === "succeeded" ? `<b class="ok">succeeded</b>`
    : r.step ? `<b>${esc(r.step)}</b> · ${mmss(r.inStep)} in step` : "<b>between steps</b>";
  return `<div class="fr${r.flash ? " adv" : ""}${r.state === "queued" ? " queued" : ""}" title="${esc(r.id)}">${r.task ? taskHref(r.task) : `<span class="rid">${esc(r.id.slice(0, 12))}</span>`}<div class="strip">${strip}</div><div class="el">${r.state === "queued" ? "—" : mmss(r.elapsed)}</div><div class="st">${what}</div></div>`;
};

/** The In-flight list: one row per run, longest-running first, the queued runs after; with none, when the last run ended (`last` is already escaped). */
export function fanList(rows: FanRow[], last: string, taskHref: (task: string) => string): string {
  const running = rows.filter((r) => r.state !== "queued"), waiting = rows.length - running.length;
  return `<div class="hd"><span>In flight · ${rows.filter((r) => r.state === "running").length}${waiting ? ` + ${waiting} queued` : ""}</span><span>elapsed</span></div>
    ${rows.length ? rows.map((r) => fanRow(r, taskHref)).join("") : `<div class="empty">No run in flight. Last run ${last}.</div>`}`;
}
