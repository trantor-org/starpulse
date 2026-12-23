// Preview only: the mock states the Star Map's phase branches were approved against (Round 22), reached with `?mock=1` and `&sim=1|2|3`.
import type { Snapshot } from "../api";

/** Seconds between the simulated tasks' steps under `&sim=N`. */
export const SIM_PERIOD = 4;
/** Preview only (Round 22's mock states): `?mock=1` puts the first two In Progress tasks in their phases, `&extra=N` adds N simulated tasks, and a banner says so. */
export function mocked(snap: Snapshot): Snapshot {
  const q = typeof location === "undefined" ? null : new URLSearchParams(location.search);
  if (q?.get("mock") !== "1") return snap;
  const now = snap.now ?? Date.now() / 1000,
    models = ["deep", "standard", "standard"];
  const spots: [string, string][] = [
    ["build", "discovery"],
    ["build", "red_proven"],
    ["deliver", "lint_green"],
    ["deliver", "pr_opened"],
    ["review_fix", "start"],
    ["build", "green"],
    ["deliver", "pushed"],
    ["build", "criteria_checked"],
  ];
  const extra = Array.from({ length: Number(q.get("extra") ?? 0) }, (_, i) => ({
    id: `SIM-${i + 1}`,
    spot: spots[i % spots.length],
    model: models[i % models.length],
  }));
  // the two tasks the mock walks: the Board's first two In Progress tasks
  const pair = (snap.flows.find((f) => f.name === "board")?.agents ?? [])
    .filter((a) => a.state === "in_progress")
    .slice(0, 2)
    .map((a) => a.id);
  const at: Record<string, [string, string]> = {
    ...(pair[0] && { [pair[0]]: ["build", "green"] as [string, string] }),
    ...(pair[1] && { [pair[1]]: ["deliver", "pr_opened"] as [string, string] }),
    ...Object.fromEntries(extra.map((e) => [e.id, e.spot])),
  };
  // `&sim=1`: each task takes the next step of one walk every SIM_PERIOD seconds, through Build, Deliver and Review Fix and out to a moon and
  // back, each task a few steps behind the one before
  // `&sim=2`: the two tasks alone walk one task's whole life, through six machines: Build, a skill it runs mid-build, Deliver, CI going red
  // then green, the review triage Deliver opens, and Review Fix, half a walk apart
  // `&sim=3`: both tasks open a PR in Deliver, then sit on the same step of the CI it opens, failing, so their dots stack on one station
  const sim = ["1", "2", "3"].includes(q.get("sim") ?? ""),
    walked: Record<string, number> = {};
  if (q.get("sim") === "3") {
    for (const id of pair)
      at[id] = performance.now() < SIM_PERIOD * 1000 ? ["deliver", "pr_opened"] : ["ci", "failing"];
    Object.assign(walked, { ci: now, deliver: now - SIM_PERIOD, build: now - 2 * SIM_PERIOD });
  } else if (q.get("sim") === "2") {
    const walk = [
      ["board", "ready"],
      ["build", "start"],
      ["build", "discovery"],
      ["build", "red_proven"],
      ["graph-traversal", "oriented"],
      ["graph-traversal", "anchored"],
      ["graph-traversal", "expanded"],
      ["build", "green"],
      ["build", "criteria_checked"],
      ["deliver", "lint_green"],
      ["deliver", "committed"],
      ["deliver", "pushed"],
      ["deliver", "pr_opened"],
      ["ci", "running"],
      ["ci", "failing"],
      ["ci", "running"],
      ["ci", "passing"],
      ["triaging-cr-reviews", "audit_active"],
      ["triaging-cr-reviews", "fix_verified"],
      ["triaging-cr-reviews", "fix_replied"],
      ["deliver", "pr_ready"],
      ["review_fix", "start"],
      ["board", "review"],
    ] as [string, string][];
    const n = Math.floor(Date.now() / 1000 / SIM_PERIOD);
    pair.forEach((id, i) => {
      const k = (n + i * Math.floor(walk.length / 2)) % walk.length;
      at[id] = walk[k];
      // a machine's last activity is the newest step either task took in it, so the drill-down ranks the machines in use first
      for (let j = walk.length - 1; j >= 0; j--) {
        const [flow] = walk[(k - j + walk.length) % walk.length];
        if (flow !== "board") walked[flow] = Math.max(walked[flow] ?? 0, (n - j) * SIM_PERIOD);
      }
    });
  } else if (sim) {
    const steps = (name: string) =>
      (snap.flows.find((f) => f.name === name)?.machine.states ?? [])
        .filter((s) => !s.final)
        .map((s): [string, string] => [name, s.id]);
    // the walk starts at Ready and ends at Review on the Board, so a task is seen entering the phases and leaving them
    const route = [
        ["board", "ready"] as [string, string],
        ...steps("build"),
        ...steps("deliver"),
        ["ci", "running"] as [string, string],
        ["ci", "passing"] as [string, string],
        ...steps("review_fix"),
        ["board", "review"] as [string, string],
      ],
      n = Math.floor(Date.now() / 1000 / SIM_PERIOD);
    Object.keys(at).forEach((id, i) => (at[id] = route[(n + i * 3) % route.length]));
  }
  const simTies: Record<string, { machine: string; state: string }> = {
    "graph-traversal": { machine: "build", state: "red_proven" },
    ci: { machine: "deliver", state: "pr_opened" },
  };
  // a walking task holds a session in each machine on the way down to its own (In Progress, then the machine that opens it), at the step that opens the next
  const inLinks = snap.flows.find((f) => f.name === "in-progress")?.machine.submachines ?? [];
  const path = (flow: string): string[] => (simTies[flow] ? [...path(simTies[flow].machine), flow] : [flow]);
  const held = (name: string): [string, [string, string]][] =>
    Object.entries(at).flatMap(([id, [flow, state]]) => {
      const p = path(flow),
        i = p.indexOf(name),
        here =
          name === "in-progress"
            ? inLinks.find((l) => l.machine === p[0])?.state
            : i < 0
              ? undefined
              : i === p.length - 1
                ? state
                : simTies[p[i + 1]].state;
      return here && flow !== "board" ? [[id, [name, here]]] : [];
    });
  const flows = snap.flows.map((f) => {
    if (f.name === "board") {
      // under `&sim=1` a walking task is on the Board's Ready or Review while the walk has it there, and In Progress while it is in a phase
      const board = (id: string, st: string) =>
        !sim || !at[id] ? st : at[id][0] === "board" ? at[id][1] : "in_progress";
      const agents = [
        ...f.agents,
        ...extra.map((e) => ({
          id: e.id,
          title: `Simulated task ${e.id}`,
          state: "in_progress",
          model: e.model,
          entered: now - 3600,
          created: now - 7200,
        })),
      ];
      return { ...f, agents: agents.map((a) => ({ ...a, state: board(a.id, a.state) })) } as typeof f;
    }
    // the skills a phase runs mid-way are tied by observation in a live board; the preview's history is empty, so the walk's own ties stand in
    const opens = Object.entries(simTies)
      .filter(([child, t]) => t.machine === f.name && walked[child] !== undefined)
      .map(([child, t]) => ({ state: t.state, machine: child, exits: {}, parent: f.name, when: "" }));
    if (opens.length)
      f = { ...f, machine: { ...f.machine, submachines: [...(f.machine.submachines ?? []), ...opens] } } as typeof f;
    if (walked[f.name] !== undefined)
      f = {
        ...f,
        last: walked[f.name],
        ...(simTies[f.name] && !f.ties?.length && { ties: [simTies[f.name]] }),
      } as typeof f;
    const mine = held(f.name);
    if (!mine.length) return f;
    const model = (id: string) =>
      snap.flows.find((b) => b.name === "board")?.agents.find((a) => a.id === id)?.model ??
      extra.find((e) => e.id === id)?.model ??
      models[0];
    return {
      ...f,
      agents: [
        ...f.agents,
        ...mine.map(([id, [, state]]) => ({ id, title: id, state, model: model(id), task: id, active: now })),
      ],
    } as typeof f;
  });
  if (typeof document !== "undefined" && !document.getElementById("mock-banner")) {
    const b = document.createElement("div");
    b.id = "mock-banner";
    b.textContent =
      "Simulated phases" +
      (extra.length ? ` · +${extra.length} tasks` : "") +
      (sim
        ? ` · ${q.get("sim") === "3" ? "2 tasks on one CI step" : `${q.get("sim") === "2" ? "2 tasks through 6 machines, " : ""}a step every ${SIM_PERIOD} s`}`
        : "");
    b.title = `${pair.join(" and ")} walk the phases`;
    b.style.cssText =
      "padding:2px 8px;border-radius:6px;font:12px Inter,system-ui,sans-serif;color:var(--run);background:color-mix(in srgb,var(--bg0) 85%,transparent);border:1px solid color-mix(in srgb,var(--run) 40%,transparent);pointer-events:none";
    document.body.appendChild(b);
  }
  return { ...snap, flows };
}
