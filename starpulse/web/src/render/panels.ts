// The click panel's content. The renderer owns when it opens; it floats over the level and never refits it.
import { queryString } from "../shared/nav";
import type { Sky } from "./sky";
import type { RawTask } from "../api";
import { linksOf, waitedKey } from "../api/pageStream";
import { streamedLinks } from "../api/streamedLinks";
import { fetchWaits } from "../api/waits";
import { lower } from "../shared/upper";

/** A task's own read, where the page holds a fresh one. */
type OwnReads = {
  fresh(id: string): { got?: { task: { dependencies: Parameters<typeof linksOf>[0] } } | null } | undefined;
};

export const esc = (s: unknown) =>
  String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]!);

const RUNNERS: Record<string, string> = { temporal: "Temporal", github: "GitHub", woodpecker: "Woodpecker" };
/** The runner a DAG name's instance prefix names, as the `Run in …` links say it. */
export const runner = (name: string) => {
  const instance = name.split("/")[0];
  return RUNNERS[instance] ?? instance.charAt(0).toUpperCase() + instance.slice(1);
};

const link = (href: string, text: string) => `<a href="${esc(href)}" target="_blank" rel="noopener">${esc(text)}</a>`;

/** A task's link: this page's own Kanban, which opens on it. */
function taskLink(id: string, text: string, search = globalThis.location?.search ?? ""): string {
  const params = new URLSearchParams(search);
  params.set("view", "kanban");
  params.set("task", id);
  return `<a href="${esc(queryString(params))}">${esc(text)}</a>`;
}

/** The machines line of a task's panel: each machine it sits on and its state there. */
export const machinesLine = (rows: { machine: string; state: string }[]) =>
  rows.map((s) => `${esc(s.machine)} · ${esc(lower(s.state))}`).join("<br>") || "none";

/** The "Depends on" line of a task's panel: each task it waits on, linked. */
const waitsLine = (dependencies: string[], search?: string) =>
  dependencies.map((id) => taskLink(waitedKey(id), id, search)).join(", ") || "none";

/** Fills the "Depends on" of the open panel with what `o` waits on: the change stream's card's links where one arrived, else
 * those of its own read where `records` holds one, else its relations, read now. A finished task the board no longer holds has
 * no `dependencies`, and the panel lists none for it. */
export async function fillWaits(panel: Element, o: RawTask, records?: OwnReads): Promise<void> {
  const cell = panel.querySelector(".waits td:last-child");
  if (!cell || !o.dependencies) return;
  const own = records?.fresh(o.id)?.got;
  const held = streamedLinks.of(o.id) ?? (own && linksOf(own.task.dependencies));
  if (held) return void (cell.innerHTML = waitsLine(held.dependencies));
  if (!o.dependencies.length) cell.textContent = "reading…";
  const waits = await fetchWaits(o.id);
  if (waits) cell.innerHTML = waitsLine(waits);
  // a card that holds links keeps them drawn
  else if (!o.dependencies.length) cell.textContent = "could not be read";
}

/** The panel of one Board task: where it stands, what it waits on, its pull requests and the machines it sits on, which its Detail fills in once read; its description is the Kanban's. */
export function taskPanel(
  o: RawTask,
  sky: Sky,
  stateName: (id: string) => string,
  search = globalThis.location?.search ?? "",
): string {
  const onBoard = (id: string, text: string) => taskLink(id, text, search);
  const machines = Object.values(sky.flows)
    .filter((f) => f.name !== "board")
    .flatMap((f) => f.agents.filter((s) => s.task === o.id).map((s) => ({ machine: f.name, state: s.state })));
  const prs = (o.prs ?? []).map((url) => link(url, `#${/(\d+)\/?$/.exec(url)?.[1] ?? url}`));
  return `<span class="x">✕</span><div class="k">task · click another dot or empty space to close</div><h2>${esc(o.id)} — ${esc(o.title)}</h2>
    <table><tr><td>Status</td><td>${esc(stateName(o.state))}</td></tr><tr><td>Model</td><td>${esc(lower(o.model))}</td></tr><tr><td>Effort</td><td>${esc(lower(o.effort ?? ""))}</td></tr>
    <tr><td>Labels</td><td>${(o.labels ?? []).map((l) => `<span class="chip">${esc(l)}</span>`).join("")}</td></tr>
    <tr class="waits"><td>Depends on</td><td>${waitsLine(o.dependencies ?? [], search)}</td></tr><tr><td>Pull request</td><td>${prs.join(", ") || "none"}</td></tr>
    <tr><td>Machines</td><td class="machines">${machines.length ? machinesLine(machines) : "reading…"}</td></tr></table>
    <div class="note">${onBoard(o.id, "Open on board ↗")}</div>`;
}
