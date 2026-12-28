import { spelled } from "../../tests/spelled";
import type { ClusterCell, ClusterPlace, ClustersModel } from "../../api";
import { v1Tasks } from "../../tests/v1Answers";
import type { ClusterTask } from "./foldClusters";

type P = [number, number];
const rect = (x0: number, y0: number, x1: number, y1: number): P[] => [
  [x0, y0],
  [x1, y0],
  [x1, y1],
  [x0, y1],
];

/** Where a drill draws a task: `polygon` and `own` as a cell has them. */
const place = (id: string, polygon: P[], own: P[] | null = null): ClusterPlace => ({ id, polygon, own });
const cell = (id: string, over: Partial<ClusterCell>): ClusterCell => ({
  id,
  title: `title ${id}`,
  state: "ready",
  lane: "Ready",
  type: "story",
  milestone: null,
  count: 1,
  held: 0,
  heldDirect: 0,
  waitsOn: [],
  drawnUnder: null,
  alternates: [],
  upstream: [],
  downstream: [],
  blockers: [],
  polygon: rect(0, 0, 1, 1),
  own: null,
  drill: [],
  children: [],
  ...over,
});

/** Two sectors the model draws as it sends them: TASK-10 holds 11 (which holds 12) and 13; TASK-20 holds 21, and its sector is an incident's. A task
 * holding others has its own cell inside its group, and the cells of what it holds tile the rest. Each sector and each task holding others carries
 * its drill, the same tasks laid out again on the whole circle: TASK-13 is a five-sided cell there, and TASK-12 six-sided in TASK-11's drill, so a
 * test can tell a drill's outline from the board's. `open` and `linked` are the model's own, not these cells' sum. */
export const clustersModel = (): ClustersModel => {
  const tenDrill = [
    place("TASK-10", rect(-0.7, -0.7, 0.7, 0.7), rect(-0.7, -0.7, 0.7, -0.3)),
    place("TASK-11", rect(-0.7, -0.3, 0, 0.7), rect(-0.7, -0.3, 0, 0.2)),
    place("TASK-12", rect(-0.7, 0.2, 0, 0.7)),
    place("TASK-13", [
      [0, -0.3],
      [0.35, -0.3],
      [0.7, -0.3],
      [0.7, 0.7],
      [0, 0.7],
    ]),
  ];
  const twentyDrill = [
    place("TASK-20", rect(-0.7, -0.7, 0.7, 0.7), rect(-0.7, -0.7, 0.7, 0)),
    place("TASK-21", rect(-0.7, 0, 0.7, 0.7)),
  ];
  const twelve = cell("TASK-12", {
    title: "The leaf",
    lane: "In progress",
    state: "working",
    milestone: "m-500",
    waitsOn: ["TASK-11"],
    drawnUnder: "TASK-11",
    upstream: ["TASK-10", "TASK-11"],
    polygon: rect(-0.9, 0.1, -0.5, 0.5),
  });
  const eleven = cell("TASK-11", {
    state: "waiting",
    lane: "Waiting",
    count: 2,
    held: 1,
    heldDirect: 1,
    waitsOn: ["TASK-10", "TASK-20"],
    drawnUnder: "TASK-10",
    alternates: ["TASK-20"],
    upstream: ["TASK-10", "TASK-20"],
    downstream: ["TASK-12"],
    blockers: [{ id: "TASK-11", held: 1 }],
    polygon: rect(-0.9, -0.25, -0.5, 0.5),
    own: rect(-0.9, -0.25, -0.5, 0.1),
    children: [twelve],
    drill: [
      place("TASK-11", rect(-0.7, -0.7, 0.7, 0.7), rect(-0.7, -0.7, 0.7, 0)),
      place("TASK-12", [
        [-0.7, 0],
        [0, 0],
        [0.7, 0],
        [0.7, 0.7],
        [0, 0.7],
        [-0.7, 0.7],
      ]),
    ],
  });
  const thirteen = cell("TASK-13", {
    waitsOn: ["TASK-10"],
    drawnUnder: "TASK-10",
    upstream: ["TASK-10"],
    polygon: rect(-0.5, -0.25, -0.1, 0.5),
  });
  const ten = cell("TASK-10", {
    state: "waiting",
    lane: "Waiting",
    count: 4,
    held: 3,
    heldDirect: 2,
    downstream: ["TASK-11", "TASK-12", "TASK-13"],
    blockers: [
      { id: "TASK-10", held: 3 },
      { id: "TASK-11", held: 1 },
    ],
    polygon: rect(-0.9, -0.5, -0.1, 0.5),
    own: rect(-0.9, -0.5, -0.1, -0.25),
    children: [eleven, thirteen],
    drill: tenDrill,
  });
  const twentyOne = cell("TASK-21", {
    state: "attention",
    lane: "Needs attention",
    waitsOn: ["TASK-20"],
    drawnUnder: "TASK-20",
    upstream: ["TASK-20"],
    polygon: rect(0.1, 0, 0.9, 0.5),
  });
  const twenty = cell("TASK-20", {
    state: "review",
    lane: "Review",
    count: 2,
    held: 1,
    heldDirect: 1,
    downstream: ["TASK-21"],
    blockers: [{ id: "TASK-20", held: 1 }],
    polygon: rect(0.1, -0.5, 0.9, 0.5),
    own: rect(0.1, -0.5, 0.9, 0),
    children: [twentyOne],
    drill: twentyDrill,
  });
  return {
    open: 9,
    linked: 6,
    blockers: [
      { id: "TASK-10", held: 3 },
      { id: "TASK-11", held: 1 },
      { id: "TASK-20", held: 1 },
    ],
    sectors: [
      {
        id: "TASK-10",
        name: "m-500",
        count: 4,
        incident: false,
        blockers: [
          { id: "TASK-10", held: 3 },
          { id: "TASK-11", held: 1 },
        ],
        polygon: rect(-0.9, -0.5, -0.1, 0.5),
        drill: tenDrill,
        roots: [ten],
      },
      {
        id: "TASK-20",
        name: "TASK-20",
        count: 2,
        incident: true,
        blockers: [{ id: "TASK-20", held: 1 }],
        polygon: rect(0.1, -0.5, 0.9, 0.5),
        drill: twentyDrill,
        roots: [twenty],
      },
    ],
  };
};

/** What a listed task or a stream card holds that the chart reads: a ready story that waits on nothing, `over` naming what differs. */
export const listed = (id: string, over: Partial<ClusterTask> = {}): ClusterTask => ({
  id,
  title: `title ${id}`,
  state: "ready",
  type: "story",
  milestone: null,
  dependencies: [],
  ...over,
});
export const waitsOn = (...ids: string[]) =>
  ids.map((id) => ({ kind: "TASK" as const, task: { id, key: id }, done: false }));

/** A Board's tasks: TASK-10 holds 11 (which holds 12) and 13, TASK-20 holds 21, which is parked on its incident; three tasks link to nothing and TASK-40 is Done. */
export const boardTasks = (): ClusterTask[] => [
  listed("TASK-10", { state: "waiting", milestone: "m-500" }),
  listed("TASK-11", { state: "waiting", dependencies: waitsOn("TASK-10") }),
  listed("TASK-12", { state: "working", milestone: "m-500", dependencies: waitsOn("TASK-11") }),
  listed("TASK-13", { milestone: "m-500", dependencies: waitsOn("TASK-10", "TASK-40") }),
  listed("TASK-20", { state: "review" }),
  listed("TASK-21", {
    state: "attention",
    dependencies: waitsOn("TASK-20").map((d) => ({ ...d, kind: "INCIDENT" })),
  }),
  listed("TASK-30"),
  listed("TASK-31"),
  listed("TASK-32"),
  listed("TASK-40", { state: "done" }),
];

/** `tasks` as one page of `GET /api/v1/tasks` answers them, with none of their links. */
export const tasksPage = (tasks = boardTasks(), position = 1) =>
  spelled(
    v1Tasks(
      position,
      tasks.map((t) => ({ ...t, dependencies: [] })),
    ),
  );

/** The unmet waits of `tasks` as one page of `GET /api/v1/taskRelations` answers them. */
export const relationsPage = (tasks = boardTasks(), position = 1) => ({
  position,
  nextPageToken: "",
  taskRelations: tasks.flatMap((t) =>
    t.dependencies.map((d) => ({
      type: "WAITS_ON",
      taskKey: t.id,
      relatedTaskKey: d.task!.id,
      criterion: null,
      source: d.kind === "INCIDENT" ? "incident.x" : null,
      done: false,
    })),
  ),
});
